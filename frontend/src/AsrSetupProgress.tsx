import { useEffect, useMemo, useRef, useState } from "react";
import "./asr-setup-progress.css";

export type AsrSetupJob = {
  id: string;
  status: "queued" | "running" | "succeeded" | "failed" | "cancelled" | "interrupted";
  stage: string;
  message: string;
  downloaded_bytes: number;
  total_bytes?: number | null;
  stage_started_at?: string | null;
  download_source_host?: string | null;
  download_source_label?: string | null;
  download_file?: string | null;
  download_speed_bytes?: number | null;
  remaining_seconds?: number | null;
  reused_bytes?: number | null;
  failure_stage?: string | null;
  error?: {
    code?: string;
    message: string;
    details?: { kind?: string; source_host?: string; file?: string; status_code?: number; http_status?: number; route?: string; exit_code?: number; log_file?: string } | null;
  } | null;
};

export type AsrSetupState = {
  backend?: "faster_whisper_local" | "volcengine_cloud";
  no_model_download?: boolean;
  status: "ready" | "running" | "running_other" | "not_ready";
  job?: AsrSetupJob | null;
  message?: string;
  required_free_bytes?: number;
  estimated_download_bytes?: number;
  workdir_ready?: boolean;
  workdir_message?: string;
  capability?: "asr" | "alignment";
  ready_capabilities?: ("asr" | "alignment")[];
};

const stages: Record<string, string> = {
  queued: "等待开始", preflight: "检查工作目录与磁盘空间", resources: "下载本机语音组件",
  python: "准备运行环境", extract_python: "解压运行环境", venv: "准备独立运行环境",
  dependencies: "安装语音组件", asr_model: "下载语音组件", align_model: "下载语音组件",
  model: "下载语音组件", verify: "检查语音组件", ready: "准备完成",
  failed: "准备失败", cancelled: "已取消", interrupted: "准备中断",
};
export const asrSetupStageLabel = (stage?: string | null, componentLabel = "语音组件") => {
  const generic: Record<string, string> = {
    download: `下载${componentLabel}`, extract: `解压${componentLabel}`, install: `安装${componentLabel}`,
    activate: `启用${componentLabel}`, verify: `检查${componentLabel}`,
  };
  return stage ? generic[stage] || stages[stage] || `正在准备${componentLabel}` : `正在准备${componentLabel}`;
};

export const asrSetupSize = (value: number) => {
  const bytes = Math.max(0, Number.isFinite(value) ? value : 0);
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${Math.floor(bytes)} B`;
};

// Old saved jobs may still include provider names and model paths in their messages.
export const asrSetupMessage = (message: string) => {
  if (/^正在从.+下载[：:]/.test(message)) return "正在下载组件";
  if (message.startsWith("正在检查缓存和选择下载来源：")) return "正在准备下载组件";
  return message;
};

const safeFile = (file?: string | null) => file && !/[:?#]/.test(file) ? file.split(/[\\/]/).at(-1) || "" : "";
const elapsedText = (seconds: number) => seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;

export function AsrSetupFailureDetails({ job, componentLabel }: { job?: AsrSetupJob | null; componentLabel?: string }) {
  if (!job?.error) return null;
  const detail = job.error.details;
  const status = detail?.status_code ?? detail?.http_status;
  const fields = [
    job.failure_stage ? `失败阶段：${asrSetupStageLabel(job.failure_stage, componentLabel)}` : "",
    typeof status === "number" && Number.isInteger(status) && status >= 100 && status <= 599 ? `HTTP ${status}` : "",
    job.error.code && /^[a-z][a-z0-9_]{0,79}$/.test(job.error.code) ? `错误代码：${job.error.code}` : "",
    Number.isSafeInteger(detail?.exit_code) ? `退出代码：${detail!.exit_code}` : "",
    safeFile(detail?.log_file) ? `日志文件：${safeFile(detail?.log_file)}` : "",
  ].filter(Boolean);
  return fields.length ? <small className="asr-setup-failure-detail">{fields.join(" · ")}</small> : null;
}

/** A byte percentage describes the current download, never the whole installation. */
export default function AsrSetupProgress({ job, componentLabel = "语音组件" }: { job: AsrSetupJob; componentLabel?: string }) {
  const [now, setNow] = useState(Date.now);
  const [rate, setRate] = useState<{ bytes: number; at: number } | null>(null);
  const sample = useRef<{ identity: string; bytes: number; at: number } | null>(null);
  const identity = `${job.id}:${job.stage}:${job.download_file || ""}`;
  const localStarted = useMemo(() => Date.now(), [identity, job.stage_started_at]);
  const reportedStarted = job.stage_started_at ? Date.parse(job.stage_started_at) : NaN;
  const started = Number.isFinite(reportedStarted) ? reportedStarted : localStarted;
  const downloaded = Math.max(0, Number.isFinite(job.downloaded_bytes) ? job.downloaded_bytes : 0);
  const downloading = ["download", "resources", "python", "asr_model", "align_model", "model"].includes(job.stage);
  const total = downloading && typeof job.total_bytes === "number" && Number.isFinite(job.total_bytes) && job.total_bytes > 0 ? job.total_bytes : null;
  const percent = total === null ? null : Math.floor(Math.min(1, downloaded / total) * 100);
  const seconds = Math.max(0, Math.floor((now - started) / 1000));
  const rateFresh = rate !== null && now - rate.at < 5000;
  const reportedRate = typeof job.download_speed_bytes === "number" && Number.isFinite(job.download_speed_bytes) && job.download_speed_bytes >= 0 ? job.download_speed_bytes : null;
  const speed = reportedRate ?? (rateFresh ? rate!.bytes : null);
  const remaining = typeof job.remaining_seconds === "number" && Number.isFinite(job.remaining_seconds) && job.remaining_seconds >= 0 ? Math.ceil(job.remaining_seconds) : null;
  const reused = typeof job.reused_bytes === "number" && Number.isFinite(job.reused_bytes) ? Math.max(0, job.reused_bytes) : 0;

  useEffect(() => {
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [identity]);
  useEffect(() => {
    const at = Date.now();
    const previous = sample.current;
    if (!previous || previous.identity !== identity || downloaded < previous.bytes) setRate(null);
    else if (at > previous.at) setRate({ bytes: (downloaded - previous.bytes) / ((at - previous.at) / 1000), at });
    sample.current = { identity, bytes: downloaded, at };
  }, [identity, downloaded]);

  return <div className="asr-setup-progress" data-stage={job.stage} data-determinate={total !== null}>
    <div className="asr-setup-progress-heading"><strong>{asrSetupStageLabel(job.stage, componentLabel)}</strong><span>{percent === null ? "进行中" : `下载 ${percent}%`}</span></div>
    <div className="asr-setup-progress-track" role="progressbar" aria-label={`${componentLabel}${total === null ? "准备" : "下载"}进度`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent === null ? undefined : percent} aria-valuetext={percent === null ? asrSetupStageLabel(job.stage, componentLabel) : `当前下载 ${percent}%`}>
      <span className={total === null ? "asr-setup-progress-fill is-indeterminate" : "asr-setup-progress-fill"} style={percent === null ? undefined : { width: `${percent}%` }} />
    </div>
    <div className="asr-setup-progress-meta">
      {downloading && <span>{total !== null ? `${reused > 0 ? "已下载/复用" : "已下载"} ${asrSetupSize(Math.min(downloaded, total))} / ${asrSetupSize(total)}` : downloaded > 0 ? `已下载 ${asrSetupSize(downloaded)}，正在获取文件大小` : "正在下载，正在获取文件大小"}</span>}
      <span>{Number.isFinite(reportedStarted) ? "阶段已用" : "本页已等待"} {elapsedText(seconds)}</span>
      {total !== null && percent !== 100 && <span>{speed !== null && speed > 0 ? `${asrSetupSize(speed)}/秒` : "下载速率待更新"}</span>}
      {total !== null && percent !== 100 && remaining !== null && <span>预计剩余 {elapsedText(remaining)}</span>}
      {reused > 0 && <span>已复用 {asrSetupSize(reused)}</span>}
    </div>
    {percent === 100 && <small>当前下载完成，等待安装与校验；通过后才可使用。</small>}
    {job.message && <small className="asr-setup-progress-message">{asrSetupMessage(job.message)}</small>}
  </div>;
}
