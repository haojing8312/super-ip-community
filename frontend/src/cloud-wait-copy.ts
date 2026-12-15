export type CloudWaitingReason = "normal_capacity" | "total_capacity" | "backup_capacity" | "unresolved_backlog" | "recovery_paused";
type WaitProgress = { phase: string; waitingReason?: CloudWaitingReason; acceptedSubmissions?: number; uncertainSubmissions?: number };
export function cloudWaitCopy(progress?: WaitProgress | null): { stage?: string; detail?: string } {
  if (!progress) return {};
  const reason = progress.waitingReason;
  const stage = progress.phase === "queued" && reason
    ? reason === "unresolved_backlog" || reason === "recovery_paused" ? "自动重试暂缓，原任务仍在查询" : "正在等待生成通道"
    : undefined;
  const accepted = Number.isInteger(progress.acceptedSubmissions) && progress.acceptedSubmissions! >= 0 && progress.acceptedSubmissions! <= 4 ? progress.acceptedSubmissions : undefined;
  const uncertain = Number.isInteger(progress.uncertainSubmissions) && progress.uncertainSubmissions! > 0 && progress.uncertainSubmissions! <= 4 ? progress.uncertainSubmissions : undefined;
  const detail = [accepted !== undefined ? `已确认提交 ${accepted} 次。` : "", uncertain ? `另有 ${uncertain} 次提交仍待核对。` : ""].filter(Boolean).join("") || undefined;
  return { stage, detail };
}
