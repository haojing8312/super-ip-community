import RawModelOutput from "../RawModelOutput";
import { formatPoints } from "../points";
import { cloudJobStatus, type CloudJob } from "../cloud-media-api";
import MediaPreview from "../MediaPreview";
import CloudBillingNotice from "../CloudBillingNotice";
import CloudTaskProgress from "../CloudTaskProgress";
import GenerationStatus from "../generation/GenerationStatus";
import { useEffect, useId, useRef, type ReactNode } from "react";
import { jobNames, jobStatuses, jobRunning, productionFile, type ProductionJob, type ProductionKind } from "../production-api";
import AudioWaveform from "./AudioWaveform";
import { FileDownloadLink, FileLocationButton } from "../LocalFileActions";
const personIcon = new URL("../reference-clone/icons/person.svg", import.meta.url).href;
const volumeIcon = new URL("../reference-clone/icons/volume-up.svg", import.meta.url).href;
const imageIcon = new URL("../reference-clone/icons/image.svg", import.meta.url).href;

function cloudJob(job?: ProductionJob) {
  return job?.execution === "cloud" || job?.inputs.options?.execution === "cloud";
}
function jobLabel(job: ProductionJob) { return job.output?.engine === "external_edit" ? "外部剪辑版本" : jobStatuses[job.status]; }
function jobStage(job?: ProductionJob) {
  return cloudJob(job) && job?.stage === "云端正在生成" ? "云端处理中（含排队）" : job?.stage || "正在处理";
}

export const productionActionLabels: Record<ProductionKind, string> = {
  narration: "生成声音", avatar: "生成视频", captions: "生成字幕", edit: "制作视频", cover: "生成封面", metadata: "生成文案",
};

/** Billing must never suppress progress, including while a cloud task is still running. */
export function ProductionTaskFeedback({ job, compact = false }: { job?: ProductionJob; compact?: boolean }) {
  if (!job) return null;
  const action = productionActionLabels[job.kind];
  return <>
    {jobRunning(job) && (job.cloud_progress ? <CloudTaskProgress progress={job.cloud_progress} action={action}
      resultLabel={job.kind === "narration" ? "声音" : job.kind === "cover" ? "封面" : "结果"} compact={compact} />
      : <GenerationStatus action={action} status={job.status} stage={jobStage(job)} startedAt={job.created_at}
        progress={cloudJob(job) ? undefined : job.progress} compact={compact} />)}
    {["failed", "interrupted", "cancelled"].includes(job.status) && <RawModelOutput text={job.raw_output} truncated={job.raw_output_truncated} />}
    <CloudBilling job={job} /><CloudBillingNotice billing={job.cloud_billing} jobId={job.cloud_job_id} />
  </>;
}

function CloudBilling({ job }: { job?: ProductionJob }) {
  if (!job || job.execution !== "cloud" && job.inputs.options?.execution !== "cloud") return null;
  if (job.cloud_billing) return null;
  const points = job.points ?? job.output?.points;
  if (points == null) return null;
  const state = job.billing_status || job.output?.billing_status;
  const label = state === "captured" || job.status === "succeeded" ? "已扣除" : state === "released" ? "已退回" : jobRunning(job) ? "已冻结" : job.status === "reconciliation_required" ? "冻结待核对" : "本次报价";
  return null;
}

export function ProductionField({ label, children, hint }: { label: string; children: ReactNode; hint?: string }) { return <label className="pd-field"><span>{label}</span>{children}{hint && <small>{hint}</small>}</label>; }
export function ProductionModal({ title, onClose, children, wide = false }: { title: string; onClose: () => void; children: ReactNode; wide?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => { const trigger = document.activeElement; const element = dialog.current; element?.showModal(); return () => { element?.close(); if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus(); }; }, []);
  return <dialog ref={dialog} className={`pd-dialog${wide ? " pd-dialog-wide" : ""}`} aria-labelledby={titleId} onCancel={event => { if (event.target !== event.currentTarget) return; event.preventDefault(); onClose(); }}><header><h2 id={titleId}>{title}</h2><button type="button" className="pd-text-button" onClick={onClose}>关闭</button></header><div className="pd-dialog-body">{children}</div></dialog>;
}
export function JobPreview({ job, cloudJob: remoteJob, kind, placeholder, onSelect, selected, blocked }: { job?: ProductionJob; cloudJob?: CloudJob; kind: ProductionKind; placeholder: string; onSelect?: (job: ProductionJob) => void; selected?: boolean; blocked?: boolean }) {
  return <section className={`pd-panel pd-result-panel pd-preview-${kind}`}><div className="pd-panel-heading"><h3>{kind === "narration" ? "配音结果" : kind === "cover" ? "封面预览" : "视频预览"}</h3>{job && <span className={`pd-status ${job.status}`}>{remoteJob?.result?.canRetryAssembly ? cloudJobStatus(remoteJob) : jobLabel(job)}{job.stale ? " · 旧版本" : ""}</span>}</div>
    <ProductionTaskFeedback job={job} />
    {job?.status === "succeeded" ? <><div className={`pd-result-media pd-result-${kind}`}>{kind === "narration" ? <div className="pd-narration-result"><div className="pd-audio-description"><strong>配音音频 · 第 {job.revision} 版稿件</strong><time>{new Date(job.created_at).toLocaleString("zh-CN", { hour12: false })}</time></div><AudioWaveform src={productionFile(job)} label="配音结果" duration={job.output?.duration} /></div> : kind === "cover" ? <img src={productionFile(job)} alt="已生成封面" /> : <MediaPreview controls preload="auto" src={productionFile(job)} />}</div><div className="pd-result-actions"><FileDownloadLink fileUrl={productionFile(job)}>下载{jobNames[kind]}</FileDownloadLink><FileLocationButton fileUrl={productionFile(job)} />{onSelect && <button type="button" className="pd-primary" disabled={blocked || job.stale || selected} onClick={() => onSelect(job)}>{selected ? "已选用" : "使用此结果"}</button>}</div></> : jobRunning(job) ? null : <div className="pd-empty"><><img className="pd-empty-icon" src={kind === "narration" ? volumeIcon : kind === "cover" ? imageIcon : personIcon} alt="" /><strong>{job?.error?.message || placeholder}</strong>{job && <p>{remoteJob?.result?.canRetryAssembly ? "片段已保存，可免费重试合成。" : job.cloud_billing?.status === "awaiting_confirmation" ? "结果已保存，费用将自动结算。" : job.cloud_billing?.status === "awaiting_cost" ? "正在查询实际费用，不会重复生成或提前扣款。" : job.status === "reconciliation_required" ? "请在原服务核对任务后再继续。" : "填写的内容和之前的作品已保留，可调整后重试。"}</p>}</></div>}
  </section>;
}
export function JobHistory({ jobs, selected, blocked, onSelect, onCancel, expanded = false }: { jobs: ProductionJob[]; selected: Partial<Record<ProductionKind, string>>; blocked: boolean; onSelect: (job: ProductionJob) => void; onCancel: (job: ProductionJob) => void; expanded?: boolean }) {
  return <details className="pd-job-history" open={expanded || undefined}><summary>生成记录与历史版本 <span>{jobs.length}</span></summary><div>{!jobs.length ? <p className="pd-muted">还没有生成记录。</p> : jobs.map(job => <article key={job.id}><div><strong>{jobNames[job.kind]} · {jobLabel(job)}</strong><small>{new Date(job.created_at).toLocaleString("zh-CN", { hour12: false })} · 稿件 v{job.revision}{job.stale ? " · 已过期" : ""}</small><ProductionTaskFeedback job={job} compact />{job.error && <p className="pd-error-text">{job.error.message}</p>}{job.status === "succeeded" && ["metadata", "captions"].includes(job.kind) && <details className="pd-history-text"><summary>查看结果</summary>{job.kind === "metadata" ? <><h4>{job.output?.title}</h4><p>{job.output?.description}</p><p>{job.output?.tags?.join(" · ")}</p><p>{job.output?.cover_lines?.join(" / ")}</p></> : <pre>{job.output?.segments?.map(row => `${row.start.toFixed(2)}–${row.end.toFixed(2)}  ${row.text}`).join("\n")}</pre>}</details>}</div><div className="pd-inline-actions">{job.status === "succeeded" && !["metadata", "captions"].includes(job.kind) && <a href={productionFile(job)} target="_blank" rel="noreferrer">打开</a>}{jobRunning(job) ? job.execution === "cloud" || job.inputs.options?.execution === "cloud" ? null : <button type="button" className="pd-secondary" disabled={blocked} onClick={() => onCancel(job)}>取消任务</button> : job.status === "succeeded" && <button type="button" className="pd-secondary" disabled={blocked || job.stale || selected[job.kind] === job.id} onClick={() => onSelect(job)}>{selected[job.kind] === job.id ? "已选用" : "使用结果"}</button>}</div></article>)}</div></details>;
}
