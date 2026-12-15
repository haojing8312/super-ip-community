import { useEffect, useRef, useState } from "react";
import { productionApi, type ProductionJob } from "../production-api";
import { cloudMediaApi, cloudPointsChanged } from "../cloud-media-api";
import { cloudTaskConfirmation } from "../cloud-task-confirmation";
import { useConfirmDialog } from "../ConfirmDialog";
import { comparePoints } from "../points";

/** All actions target the original local job; confirmation never submits a new project. */
export default function CloudRecoveryActions({ job, userId, disabled, onUpdated }: {
  job: ProductionJob; userId: string; disabled?: boolean; onUpdated: () => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  const lock = useRef(false);
  const identity = useRef({ id: job.id, userId, disabled });
  identity.current = { id: job.id, userId, disabled };
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const confirm = useConfirmDialog();
  const remote = job.cloud_recovery;
  async function act(continuing: boolean) {
    if (lock.current || disabled) return;
    lock.current = true; setBusy(true); setFailure("");
    const id = job.id, owner = userId;
    const current = () => alive.current && identity.current.id === id && identity.current.userId === owner && !identity.current.disabled;
    try {
      if (!continuing) {
        if (remote?.can_retry_assembly) await cloudMediaApi.retryAssembly(remote.job_id);
        await productionApi.recover(id);
      } else {
        const account = await cloudMediaApi.context();
        if (!current()) return;
        if (account.user_id !== owner) throw new Error("当前账号已变化，请返回原任务后重试。");
        if (account.unresolved_submissions?.length) throw new Error("请先核对尚未确认的提交。");
        const { quote, source_job_id } = await productionApi.continueQuote(id, crypto.randomUUID());
        const points = await cloudMediaApi.balance();
        if (!current()) return;
        if (!quote.workbuddy && comparePoints(points.available, quote.points) === -1) throw new Error("请核对所选服务的可用状态。");
        if (!await confirm(cloudTaskConfirmation({ operation: quote.operation, quote, availablePoints: points.available })) || !current()) return;
        // The server persists this attempt before scheduling. Refreshing after
        // an uncertain response finds the same attempt; never auto-repost here.
        await productionApi.continueCloud(id, { request_id: crypto.randomUUID(), quote_id: quote.id, accepted_points: quote.points, source_job_id });
      }
      cloudPointsChanged();
    } catch (error) {
      if (current()) setFailure(error instanceof Error ? error.message : "核对未完成，请稍后重试原任务。");
    } finally {
      try { if (alive.current) await onUpdated(); } catch { if (alive.current) setFailure("任务进度暂未更新，请继续核对原任务，避免重复提交。"); }
      lock.current = false; if (alive.current) setBusy(false);
    }
  }
  if (job.execution !== "cloud") return null;
  return <div className="pd-cloud-recovery">
    {remote?.total_parts != null && <p>视频片段已完成 {remote.completed_parts || 0} / {remote.total_parts}</p>}
    {job.status === "succeeded" ? <p role="status">原任务结果已恢复，可关闭窗口继续制作。</p> : ["queued", "running"].includes(job.status) ? <p role="status">正在继续原任务，已有稿件和配音保留。</p> : <>
      {job.stale && <p>稿件或配音已变化，可核对旧结果；继续生成前请返回原版本。</p>}
      <button type="button" className="pd-secondary" disabled={disabled || busy} onClick={() => void act(false)}>{busy ? "正在处理…" : remote?.can_retry_assembly ? "免费重试合成并恢复" : "核对并恢复原任务"}</button>
      {remote?.can_continue && !job.stale && <><p>沿用原稿件、配音和形象，保留成功片段，只为未完成部分确认新的费用。</p><button type="button" className="pd-primary" disabled={disabled || busy} onClick={() => void act(true)}>继续原任务未完成部分</button></>}
    </>}
    {failure && <p className="pd-error-text" role="alert">{failure}</p>}
  </div>;
}
