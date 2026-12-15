import { useScopedError } from "./Notifications";
import { useId, useRef, useState } from "react";
import { api } from "./api";

type Target = {
  id: string; platform: string; status: string;
  work_id?: string; task_id?: string; record_id?: string; status_conflict?: boolean;
};

export default function PublishWorkLink({ batchId, version, snapshotHash, target, onChanged, onError }: {
  batchId: string; version: number; snapshotHash: string; target: Target;
  onChanged: () => void; onError: (error: unknown) => void;
}) {
  const fieldId = useId();
  const pending = useRef(false);
  const [link, setLink] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  if (target.platform !== "douyin" || target.status !== "unknown" || target.work_id
      || target.task_id || target.record_id || target.status_conflict) return null;

  const verify = async () => {
    if (pending.current || !link.trim()) return;
    pending.current = true;
    setBusy(true);
    setError("");
    try {
      await api(`/publishing/batches/${encodeURIComponent(batchId)}/targets/${encodeURIComponent(target.id)}/verify-work`, {
        method: "POST", body: JSON.stringify({ expected_version: version, snapshot_hash: snapshotHash, work_url: link.trim() }),
        signal: AbortSignal.timeout(180000),
      });
      onChanged();
    } catch (reason) {
      setError(reason instanceof Error ? reason : "核对未完成，请稍后重试。");
      onError(reason);
    } finally {
      pending.current = false;
      setBusy(false);
    }
  };

  return <details className="publish-pending-review publish-work-link">
    <summary>已在抖音看到这条视频？</summary>
    <div aria-busy={busy}>
      <label htmlFor={fieldId}>作品分享链接</label>
      <textarea id={fieldId} rows={2} maxLength={4096} value={link} disabled={busy}
        placeholder="粘贴抖音作品链接或整段分享文案" aria-describedby={`${fieldId}-help`}
        onChange={event => { setLink(event.target.value); setError(""); }} />
      <p id={`${fieldId}-help`} className="publish-muted">核对账号、内容和发布时间后，将这条记录更新为已发布。</p>
      {error && <p className="publish-unknown" role="alert">{error}</p>}
      <button type="button" className="secondary" disabled={busy || !link.trim()} onClick={() => void verify()}>
        {busy ? "正在核对抖音作品…" : "核对并更新发布记录"}
      </button>
    </div>
  </details>;
}
