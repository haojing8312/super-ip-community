import { ReadFreshnessContext } from "../read-freshness";
import { useContext, useEffect, useState, type ReactNode } from "react";
import { generationDuration, generationElapsedSeconds, generationIsActive, generationStage, measuredGenerationProgress, type GenerationStatusValue } from "./generation-status";
import "./GenerationStatus.css";

export type { GenerationStatusValue } from "./generation-status";
export type GenerationStatusProps = {
  action: string;
  status: GenerationStatusValue;
  stage?: string;
  startedAt?: string | null;
  finishedAt?: string | null;
  /** A real percentage for the current stage, never an estimated total percentage. */
  progress?: number | null;
  error?: string | null;
  detail?: ReactNode;
  actions?: ReactNode;
  /** Billing and download feedback can coexist with generation feedback. */
  children?: ReactNode;
  className?: string;
  compact?: boolean;
  active?: boolean;
  stale?: boolean;
};

/** <GenerationStatus action="生成声音" status={job.status} stage={job.stage} startedAt={job.created_at} /> */
export default function GenerationStatus({ action, status, stage, startedAt, finishedAt, progress, error, detail, actions, children, className = "", compact = false, active = true, stale: requestedStale = false }: GenerationStatusProps) {
  const stale = requestedStale || useContext(ReadFreshnessContext);
  const [now, setNow] = useState(Date.now);
  const running = generationIsActive(status);
  useEffect(() => {
    if (stale || !active || !running || !startedAt || finishedAt) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [active, running, startedAt, finishedAt, stale]);
  const elapsed = stale ? null : generationElapsedSeconds(startedAt, finishedAt, running, now);
  const measured = measuredGenerationProgress(progress);
  const label = stale ? "进度暂未更新" : stage?.trim() || generationStage(action, status);
  return <div className={`generation-status${compact ? " generation-status--compact" : ""}${className ? ` ${className}` : ""}`} data-status={status} role="group" aria-label={`${action}状态`}>
    <div className="generation-status__heading">
      {running && !stale && <span className="generation-status__spinner" aria-hidden="true" />}
      <strong role="status" aria-live="polite" aria-atomic="true">{label}</strong>
      {elapsed !== null && <span className="generation-status__elapsed" aria-live="off">{status === "queued" ? "已等待" : "已用"} {generationDuration(elapsed)}</span>}
    </div>
    {running && !stale && <div className="generation-status__progress">
      <progress max={100} value={measured} aria-label={`${action}当前阶段进度`} />
      {measured !== undefined && <span>阶段进度 {Math.round(measured * 10) / 10}%</span>}
    </div>}
    {detail && <div className="generation-status__detail">{detail}</div>}
    {error && <p className="generation-status__error" role="alert">{error}</p>}
    {children && <div className="generation-status__supplement">{children}</div>}
    {actions && <div className="generation-status__actions">{actions}</div>}
  </div>;
}
