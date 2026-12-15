import { useEffect, useRef, useState } from "react";
import { cloudMediaApi, type CloudJob } from "./cloud-media-api";
import { notifyFailure } from "./Notifications";
import { useConfirmDialog } from "./ConfirmDialog";
import { confirmCloudGeneration, submitConfirmedCloudGeneration } from "./generation/cloud-generation";

export default function AvatarAssemblyStatus({ job, disabled, onUpdated }: { job: CloudJob; disabled?: boolean; onUpdated?: () => void | Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [continued, setContinued] = useState(false);
  const confirm = useConfirmDialog();
  const active = useRef(true);
  const currentId = useRef(job.id);
  currentId.current = job.id;
  useEffect(() => { active.current = true; setContinued(false); return () => { active.current = false; }; }, [job.id]);
  const parts = job.result;
  if (!parts?.totalParts) return null;
  async function retry() {
    if (busy) return;
    setBusy(true);
    try { await cloudMediaApi.retryAssembly(job.id); await onUpdated?.(); }
    catch (error) { notifyFailure(error, "合成请求未确认，请刷新记录后重试。"); }
    finally { setBusy(false); }
  }
  async function resume() {
    if (busy || continued) return;
    setBusy(true);
    try {
      const prepared = await confirmCloudGeneration({ input: { operation: job.operation === "economy_avatar" ? "economy_avatar" : "photo_avatar" }, retryPhotoJobId: job.id,
        confirm, isCurrent: () => active.current && currentId.current === job.id });
      if (!prepared) return;
      const result = await submitConfirmedCloudGeneration(prepared, { beforeSubmit: () => active.current && currentId.current === job.id });
      if (result) setContinued(true);
      await onUpdated?.();
    } catch (error) { notifyFailure(error, "继续生成未确认，请先查看任务记录，避免重复提交。"); }
    finally { setBusy(false); }
  }
  return <div className="cloud-template-actions" aria-live="polite">
    <p>视频片段已完成 {parts.completedParts} / {parts.totalParts}</p>
    {parts.sourceJobId && <p>本次沿用原任务已完成的片段，仅结算本次新增生成费用。</p>}
    {parts.continuationJobId && <p>未完成片段已提交，可在新的生成记录中查看进度。</p>}
    {parts.canRetryGeneration && <><p>已完成片段会继续使用，只为未完成部分确认新的生成信息。</p><button type="button" className="secondary pd-secondary" disabled={disabled || busy || continued} onClick={() => void resume()}>{continued ? "已提交，可在生成记录中查看" : busy ? "正在处理…" : "继续生成未完成片段"}</button></>}
    {parts.canRetryAssembly && <><p>已完成片段会继续保留，重试合成只处理已有片段。</p><button type="button" className="secondary pd-secondary" disabled={disabled || busy} onClick={() => void retry()}>{busy ? "正在提交合成…" : "免费重试合成"}</button></>}
  </div>;
}
