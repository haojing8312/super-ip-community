import { useEffect, useState } from "react";
import { cloudWaitCopy, type CloudWaitingReason } from "./cloud-wait-copy";
import GenerationStatus from "./generation/GenerationStatus";
import "./cloud-task-progress.css";

export type CloudNodeProgress = {
  phase: "running" | "finalizing" | "queued" | "preparing"; startedAt?: string; nodeId?: string;
  waitingReason?: CloudWaitingReason; acceptedSubmissions?: number; uncertainSubmissions?: number;
  value?: number; max?: number; percent?: number; updatedAt: string; stale: boolean;
};

export default function CloudTaskProgress({ progress, action = "生成", resultLabel = "结果", compact = false, active = true }: { progress?: CloudNodeProgress | null; action?: string; resultLabel?: string; compact?: boolean; active?: boolean }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { if(!progress || !active)return; const timer=setInterval(()=>setNow(Date.now()),1000); return ()=>clearInterval(timer); },[Boolean(progress), active]);
  if (!progress) return null;
  const age = now - Date.parse(progress.updatedAt);
  const stale = progress.stale || !Number.isFinite(age) || age > 120_000 || age < -60_000;
  const waiting = cloudWaitCopy(progress);
  const stage = waiting.stage || (progress.phase === "queued" ? "云端排队中" : progress.phase === "preparing" ? `正在准备${action}…`
    : progress.phase === "finalizing" ? `正在确认并保存${resultLabel}` : `正在${action}…`);
  const detail = stale ? `上次更新于 ${Number.isFinite(Date.parse(progress.updatedAt)) ? new Date(progress.updatedAt).toLocaleTimeString() : "未知时间"}。显示上次读取的状态。`
    : progress.phase === "running" && progress.percent != null ? "显示当前处理阶段的进度。" : progress.phase === "queued" ? "离开此页面不会中断生成。" : undefined;
  return <GenerationStatus className="cloud-node-progress" action={action} status={progress.phase} stage={stage} startedAt={progress.startedAt}
    progress={progress.phase === "running" ? progress.percent : undefined} detail={[detail, waiting.detail].filter(Boolean).join(" ") || undefined} compact={compact} active={active} stale={stale} />;
}
