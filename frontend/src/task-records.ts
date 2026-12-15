export type TaskSource = "acquisition" | "manual_publishing" | "replica" | "preparation_speech" | "content_prepare" | "learning" | "projects" | "production" | "media" | "publishing" | "editing" | "handoffs" | "cloud" | "preparation" | "writing" | "transcription" | "voices" | "scenes" | "orchestration" | "downloads" | "reviews" | "covers" | "creation_writing" | "creations";
export type WorkflowLocation = { project_id?: string; run_id?: string; step?: 1 | 2 | 3 | 4 | 5 | 6 | 7; child_id?: string; stage?: string; job_id?: string; kind?: string; template_id?: string; segment_id?: string; account_id?: string; publishing_batch_id?: string; target_id?: string; platform?: string; workflow_action?: "resume" };
export type TaskTarget = { source: TaskSource; id: string } & WorkflowLocation;
export type TaskRecord = { key: string; title: string; kind: string; status: string; state: "running" | "attention" | "ended"; time: string; target: TaskTarget; steps: number };
export type TaskInput = { id: string; status?: string; billing_status?: string; result?: { billing?: { status?: string } }; title?: string; name?: string; script?: string; product?: string; kind?: string; operation?: string; cloud_job_id?: string; project_id?: string; media_job_id?: string; result_job_id?: string; created_at?: string; createdAt?: string; updated_at?: string; inputs?: { title?: string; text?: string; industry?: string; product_name?: string }; snapshot?: { title?: string; script?: string }; metadata?: { title?: string } };
export const TASK_SOURCES: { id: TaskSource; label: string; path: string }[] = [
  { id: "manual_publishing", label: "人工发布清单", path: "/manual-publishing/plans?limit=100" },
  { id: "preparation_speech", label: "视频内容识别", path: "/publish-preparation/speech-jobs" },
  { id: "content_prepare", label: "视频发布信息", path: "/content-center/imports/preparations" },
  { id: "creation_writing", label: "正文生成", path: "/creation-writing" },
  { id: "preparation", label: "标题封面", path: "/publish-preparation/jobs" },
  { id: "learning", label: "对标与选题", path: "/learning/runs?limit=100" },
  { id: "projects", label: "写稿", path: "/video-copy/projects" },
  { id: "production", label: "视频制作", path: "/production/jobs" },
  { id: "media", label: "数字人视频", path: "/media/jobs" },
  { id: "publishing", label: "发布", path: "/publishing/batches?limit=100" },
  { id: "editing", label: "AI 剪辑", path: "/ai-edit/projects" },
  { id: "handoffs", label: "外部协作", path: "/media/handoffs" },
  { id: "cloud", label: "云端生成", path: "/cloud-media/context" },
];
const statuses: Record<string, string> = { scheduled: "等待定时发布", accepted: "已接收", needs_input: "需要补充资料", needs_user_action: "需要处理", paused: "已暂停", paused_auth: "账号需要重新登录", uploading: "正在上传", creating_flow: "正在准备发布", submitted: "已提交，等待结果", unknown: "正在核对结果", queued: "等待开始", running: "进行中", processing: "进行中", submitting: "正在提交", succeeded: "已完成", completed: "已完成", published: "已发布", failed: "未完成", interrupted: "已中断", cancelled: "已取消", awaiting_workbuddy: "等待外部工具", pending: "等待处理", prepared: "待继续", draft: "草稿", approved: "待制作", incomplete: "部分完成", partial: "部分完成", partial_success: "部分完成", reconciliation_required: "费用待核对", awaiting_confirmation: "需要处理", awaiting_funds: "积分待补足" };
const kinds: Record<string, string> = { brain: "对标分析", topics: "选题", scripts: "写稿", marketing: "营销文案", narration: "配音", avatar: "数字人", captions: "字幕", edit: "剪辑", cover: "封面", metadata: "标题文案" };
export function taskState(status: string): TaskRecord["state"] {
  if (["queued", "running", "processing", "submitting", "accepted", "uploading", "creating_flow", "submitted", "scheduled"].includes(status)) return "running";
  if (["failed", "interrupted", "incomplete", "partial", "partial_success", "reconciliation_required", "awaiting_workbuddy", "awaiting_confirmation", "awaiting_funds", "pending", "prepared", "draft", "approved", "needs_input", "needs_user_action", "paused", "paused_auth", "unknown"].includes(status)) return "attention";
  return ["succeeded", "completed", "published", "cancelled"].includes(status) ? "ended" : "attention";
}
export function buildTaskRecords(data: Partial<Record<TaskSource, TaskInput[]>>): TaskRecord[] {
  const projects = new Map((data.projects || []).map(row => [row.id, row]));
  const records: TaskRecord[] = [];
  const production = new Map<string, TaskInput[]>();
  for (const row of data.production || []) {
    const key = row.project_id || row.id;
    production.set(key, [...(production.get(key) || []), row]);
  }
  for (const source of TASK_SOURCES) {
    if (source.id === "production") continue;
    for (const row of data[source.id] || []) {
      if (source.id === "projects" && production.has(row.id)) continue;
      const billing = row.result?.billing?.status || row.billing_status;
      const billingNeedsAction = billing === "awaiting_funds" || billing === "awaiting_confirmation";
      if (source.id === "cloud" && !billingNeedsAction && ((data.production || []).some(job => job.cloud_job_id === row.id) || row.media_job_id && (data.media || []).some(job => job.id === row.media_job_id))) continue;
      // Completed external handoffs are represented by their saved video result.
      if (source.id === "handoffs" && (row.result_job_id || row.media_job_id) && (data.media || []).some(job => job.id === (row.result_job_id || row.media_job_id))) continue;
      const raw = row.status || "draft";
      records.push({ key: `${source.id}:${row.id}`, title: (row.title || row.name || row.product || row.inputs?.product_name || row.inputs?.industry || row.snapshot?.title || row.metadata?.title || row.script || row.snapshot?.script || source.label).trim().slice(0, 120), kind: kinds[row.kind || ""] || ({ tts: "云端配音", voice_clone: "声音克隆", lip_sync: "数字人视频", photo_avatar: "图片数字人" } as Record<string,string>)[row.operation || ""] || source.label,
        status: billingNeedsAction ? `${statuses[raw] || "生成结果已保留"} · 积分待处理` : statuses[raw] || "查看进度", state: billingNeedsAction ? "attention" : taskState(raw), time: row.updated_at || row.created_at || row.createdAt || "", target: { source: source.id, id: row.id }, steps: 1 });
    }
  }
  for (const [projectId, jobs] of production) {
    const sorted = [...jobs].sort((a, b) => (b.updated_at || b.created_at || "").localeCompare(a.updated_at || a.created_at || ""));
    const row = sorted.find(job => taskState(job.status || "") === "running") || sorted[0];
    const project = projects.get(projectId);
    const raw = row.status || "draft";
    records.push({ key: `production:${projectId}`, title: (project?.product || row.inputs?.title || row.inputs?.text || "视频制作").slice(0, 120), kind: `视频制作 · ${kinds[row.kind || ""] || "制作"}`, status: statuses[raw] || "查看进度", state: taskState(raw), time: row.updated_at || row.created_at || "", target: { source: "production", id: projectId }, steps: jobs.length });
  }
  return records.sort((a, b) => b.time.localeCompare(a.time));
}
