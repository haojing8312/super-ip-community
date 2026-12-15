export type GenerationStatusValue = "preparing" | "queued" | "running" | "finalizing" | "succeeded" | "failed" | "cancelled" | "interrupted" | "reconciliation_required";

export function generationIsActive(status: GenerationStatusValue): boolean {
  return ["preparing", "queued", "running", "finalizing"].includes(status);
}

/** Only a measured percentage supplied by the caller may become a progress value. */
export function measuredGenerationProgress(value?: number | null): number | undefined {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 100 ? value : undefined;
}

/** Completed tasks need an actual end timestamp; rendering time is never a completion time. */
export function generationElapsedSeconds(startedAt: string | null | undefined, finishedAt: string | null | undefined, running: boolean, now: number): number | null {
  if (!startedAt) return null;
  const start = Date.parse(startedAt);
  const end = finishedAt ? Date.parse(finishedAt) : running ? now : NaN;
  return Number.isFinite(start) && Number.isFinite(end) && end >= start ? Math.floor((end - start) / 1000) : null;
}

export function generationDuration(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds));
  if (whole < 60) return `${whole} 秒`;
  if (whole < 3600) return `${Math.floor(whole / 60)} 分 ${whole % 60} 秒`;
  return `${Math.floor(whole / 3600)} 小时 ${Math.floor(whole % 3600 / 60)} 分`;
}

export function generationStage(action: string, status: GenerationStatusValue): string {
  switch (status) {
    case "preparing": return `正在准备${action}…`;
    case "queued": return "正在排队…";
    case "running": return `正在${action}…`;
    case "finalizing": return "正在保存结果…";
    case "succeeded": return `${action}完成`;
    case "failed": return `${action}失败`;
    case "cancelled": return "已取消";
    case "interrupted": return "已中断";
    case "reconciliation_required": return "正在核对原任务";
  }
}
