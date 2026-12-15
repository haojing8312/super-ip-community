import { useEffect, useRef, type ReactNode } from "react";
import type { CloudJob, CloudBillingInfo } from "../cloud-media-api";
import type { CloudNodeProgress } from "../CloudTaskProgress";
import type { ProductionJob } from "../production-api";
import type { MediaJob } from "../api";
import { cloudSettlement } from "../cloud-media-api";
import { productionFile } from "../production-api";
import MediaPreview from "../MediaPreview";
import { FileDownloadLink, FileLocationButton } from "../LocalFileActions";
import CloudBillingNotice from "../CloudBillingNotice";
import AvatarAssemblyStatus from "../AvatarAssemblyStatus";
import SaveAvatarTemplate from "../SaveAvatarTemplate";
import TaskNumber from "../TaskNumber";
import GenerationStatus, { type GenerationStatusValue } from "./GenerationStatus";

export type AvatarVideoResultData = {
  id: string; status: GenerationStatusValue; stage?: string; createdAt?: string;
  progress?: number; nodeProgress?: CloudNodeProgress; billing?: CloudBillingInfo;
  cloudId?: string; remote?: CloudJob; error?: string; url?: string; stale?: boolean;
  revision?: number; canSaveTemplate?: boolean; production?: boolean;
};
export function productionAvatarResult(job?: ProductionJob, remote?: CloudJob): AvatarVideoResultData | undefined {
  if (!job) return undefined;
  return { id: job.id, status: job.status, stage: job.stage, createdAt: job.created_at, production: true,
    progress: job.execution === "cloud" || job.inputs.options?.execution === "cloud" ? undefined : job.progress,
    nodeProgress: job.cloud_progress, billing: job.cloud_billing, cloudId: job.cloud_job_id, remote,
    error: job.error?.message, url: job.status === "succeeded" ? productionFile(job) : undefined,
    stale: job.stale, revision: job.revision,
    canSaveTemplate: !!job.cloud_job_id && (job.status === "succeeded" || !!remote?.result?.templateAssetId) };
}
export function cloudAvatarResult(job?: CloudJob): AvatarVideoResultData | undefined {
  if (!job) return undefined;
  return { id: job.id, status: job.status === "submitting" ? "preparing" : job.status, stage: job.stage,
    createdAt: job.created_at || job.createdAt, nodeProgress: job.progress, billing: job.result?.billing,
    cloudId: job.id, remote: job, error: job.error?.message,
    url: job.status === "succeeded" && job.file_url?.startsWith("/api/") ? job.file_url : undefined,
    canSaveTemplate: !!(job.result?.templateAssetId || job.result?.assetId) };
}
export function localAvatarResult(job?: MediaJob): AvatarVideoResultData | undefined {
  if (!job) return undefined;
  return { id: job.id, status: job.status, stage: job.stage, createdAt: job.created_at, progress: job.progress,
    error: job.error?.message, revision: job.revision ?? undefined, url: job.status === "succeeded" ? job.file_url || `/api/media/jobs/${encodeURIComponent(job.id)}/file` : undefined };
}

export default function AvatarVideoResult({ value, active, blocked, selected, onSelect, onRefresh, onSaved, children }: {
  value?: AvatarVideoResultData; active: boolean; blocked?: boolean; selected?: boolean;
  onSelect?: () => void; onRefresh?: () => void | Promise<void>; onSaved?: () => void | Promise<void>; children?: ReactNode;
}) {
  const video = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const element = video.current;
    if (!active) element?.pause();
    return () => { element?.pause(); };
  }, [active, value?.id, value?.url]);
  const running = value && ["queued", "preparing", "running", "finalizing"].includes(value.status);
  const node = running ? value.nodeProgress : undefined;
  return <section className="pd-panel generation-avatar-result"><div className="pd-panel-heading"><h3>视频预览</h3>{value?.stale && <span className="pd-status">来源已变化</span>}</div>
    {value ? <>
      <GenerationStatus action="生成视频" status={node?.phase || value.status} stage={value.status === "failed" ? "视频生成失败" : node?.phase === "finalizing" ? "正在保存视频" : value.stage}
        startedAt={value.createdAt} progress={node?.phase === "running" ? node.percent : node ? undefined : running ? value.progress : undefined}
        error={value.error} active={active} detail={node?.stale ? "进度暂未更新，仍在查询原任务。" : undefined}>
        <CloudBillingNotice billing={value.billing} jobId={value.cloudId} />
        {!value.billing && value.remote && <p className="pd-muted">{cloudSettlement(value.remote)}</p>}
      </GenerationStatus>
      {value.status === "failed" && value.cloudId && <TaskNumber label="任务编号" value={value.cloudId} />}
      {!value.production && value.remote?.result?.totalParts && <AvatarAssemblyStatus key={`${value.id}:${value.remote.result.canRetryAssembly}`} job={value.remote} disabled={blocked || !active} onUpdated={async () => { await onRefresh?.(); }} />}
      {value.status === "succeeded" && value.url && <>
        <MediaPreview ref={video} key={value.id} className="generation-avatar-result-video" controls preload="metadata" src={value.url} aria-label="数字人视频结果" />
        <div className="pd-inline-actions"><FileDownloadLink fileUrl={value.url}>下载视频</FileDownloadLink><FileLocationButton fileUrl={value.url} />{onSelect && <button type="button" className="pd-primary" disabled={blocked || selected || value.stale} onClick={onSelect}>{selected ? "已选用" : "使用此结果"}</button>}</div>
      </>}
      {value.cloudId && value.canSaveTemplate && <SaveAvatarTemplate key={value.cloudId} jobId={value.cloudId} disabled={blocked} onSaved={async () => { await onRefresh?.(); await onSaved?.(); }} />}
      {value.stale && <p className="pd-muted">这份视频来自之前的输入，仍可查看和下载；请更新后再继续制作。</p>}
      {value.status === "reconciliation_required" && <p className="pd-error-text">原任务结果正在核对，请继续查看原任务，避免重复提交。</p>}
    </> : <div className="pd-empty"><strong>暂无预览视频</strong></div>}
    {children}
  </section>;
}
