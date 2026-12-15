import './task-progress-status.css';

/** Only task-reported progress. Missing/stale numbers never become a fabricated zero. */
export default function TaskProgressStatus({ status, label, stage, progress, stale = false }: {
  status: string; label: string; stage?: string; progress?: number | null; stale?: boolean;
}) {
  const running = ['running', 'processing', 'rendering', 'submitting', 'uploading'].includes(status);
  const percent = !stale && running && typeof progress === 'number' && Number.isFinite(progress) ? Math.min(100, Math.max(0, progress)) : undefined;
  const stageLabel = running || ['pending', 'queued'].includes(status) ? stage || label : label;
  return <div className={`task-progress-status${stale ? ' is-stale' : ''}`} data-status={status}>
    <div><span>{stale ? '上次状态：' : ''}{stageLabel}</span>{(percent !== undefined || stageLabel !== label) && <strong>{percent === undefined ? label : `${Math.round(percent)}%`}</strong>}</div>
    {percent !== undefined && <progress max={100} value={percent} aria-label="制作进度" />}
    {stale && <small>进度暂未更新，正在保留上次结果。</small>}
  </div>;
}
