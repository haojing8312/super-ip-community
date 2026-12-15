import { useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { creatorManagementUrl } from "./PublishConflictNotice";
import PublishWorkLink from "./PublishWorkLink";

export default function PublishPendingReview({ batchId, version, snapshotHash, target, onChanged, onError }: {
  batchId: string; version: number; snapshotHash: string;
  target: { id: string; platform: string; status: string; work_id?: string; task_id?: string; record_id?: string; status_conflict?: boolean };
  onChanged: () => void; onError: (error: unknown) => void;
}) {
  const confirm = useConfirmDialog();
  const [busy, setBusy] = useState(false);
  if (target.status !== "unknown") return null;
  const url = creatorManagementUrl(target.platform);
  const resolve = async () => {
    if (busy) return;
    if (!await confirm({title:"确认平台没有这条视频？",message:"请先在此账号的平台作品管理中检查发布、审核中及定时作品，确认均没有这条视频。",note:"确认后会解除重复拦截，但不会自动发表；如果核对有误，再次提交可能造成重复发布。",confirmLabel:"已核对，确认未发布",cancelLabel:"继续核对"})) return;
    setBusy(true);
    try { await api(`/publishing/batches/${encodeURIComponent(batchId)}/targets/${encodeURIComponent(target.id)}/confirm-not-published`, {
      method:"POST",body:JSON.stringify({expected_version:version,snapshot_hash:snapshotHash,checked_platform:true,confirm_not_published:true})});onChanged(); }
    catch(error) { onError(error); }
    finally { setBusy(false); }
  };
  return <div className="publish-pending-review"><p>先核对平台作品，避免重复发表。</p>{url && <a href={url} target="_blank" rel="noreferrer">打开平台作品管理 ↗</a>}
    <PublishWorkLink batchId={batchId} version={version} snapshotHash={snapshotHash} target={target} onChanged={onChanged} onError={onError} />
    {!target.work_id && !target.task_id && !target.record_id && <button type="button" className="secondary" disabled={busy} onClick={() => void resolve()}>{busy ? "正在保存核对结果…" : "已在平台核对，确认未发布"}</button>}
  </div>;
}
