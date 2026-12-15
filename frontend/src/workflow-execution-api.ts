import { api } from "./api";
import type { TaskTarget } from "./task-records";

export type WorkflowAction = "resume_edit" | "choose_template" | "takeover" | "resume" | "retry" | "approve" | "pause" | "cancel";
export type WorkflowReason = { code: string; message: string; next_action?: string };
export type WorkflowChild = { id: string; stage: string; kind: string; status: string; job_id: string | null;
  label?: string;
  required?: boolean;
  business_number?: string | null;
  parent_id?: string; index?: number;
  attempt: number | null; updated_at: string | null; result_available: boolean; error: WorkflowReason | null; resume_target: TaskTarget };
export type WorkflowStage = { id: string; step: 1 | 2 | 3 | 4 | 5 | 6 | 7; label: string; status: string;
  children: WorkflowChild[]; blocking_reason: WorkflowReason | null; allowed_actions: WorkflowAction[]; resume_target: TaskTarget | null };
export type WorkflowExecution = { id: string; project_id: string; version: number; control_version: number;
  schema_version?: number; video_aspect?: "portrait" | "landscape"; presenter_mode?: "presenter" | "narration";
  publication?: { status: string; publish_at: string | null; batch_id: string; source?: string; counts?: Record<string,number> } | null;
  automation?: { publishing?: { timezone?: string } } | null;
  business_number?: string | null; elapsed_seconds?: number | null;
  asset_preparation?: { phase: "uploading" | "validating"; bytes_done: number; bytes_total: number } | null;
  speech_wait?: { id: string; status: string; message: string; needs_attention: boolean } | null;
  goal?: string; goal_completed?: boolean; next_action?: { label: string; target: TaskTarget } | null;
  control_mode: "automatic" | "manual"; status: string; current_stage: string; stages: WorkflowStage[];
  children: WorkflowChild[]; blocking_reason: WorkflowReason | null; allowed_actions: WorkflowAction[];
  resume_target: TaskTarget; created_at: string | null; updated_at: string | null };
export type WorkflowExecutionSummary = Omit<WorkflowExecution, "stages" | "children"> & { summary: true; stages: { id: string; label: string }[]; children: [] };
const id = encodeURIComponent;
export const workflowExecutionApi = {
  control: (runId: string, action: "pause" | "cancel", expected_version: number) => api<unknown>(`/production/runs/${id(runId)}/${action}`, { method: "POST", body: JSON.stringify({ expected_version }) }),
  project: (projectId: string, signal?: AbortSignal) => api<{ execution: WorkflowExecution | null }>(`/production/projects/${id(projectId)}/execution`, { signal }),
  run: (runId: string, signal?: AbortSignal) => api<{ execution: WorkflowExecution }>(`/production/runs/${id(runId)}/execution`, { signal }),
  takeover: (runId: string, expected_version: number) => api<{ execution: WorkflowExecution }>(`/production/runs/${id(runId)}/takeover`, { method: "POST", body: JSON.stringify({ expected_version }) }),
};
export const workflowStatusNames: Record<string, string> = { published: "已发布", submitted: "已提交平台", processing: "平台处理中", needs_user_action: "需要处理", paused_auth: "账号需要重新登录", unknown: "正在核对结果", draft: "待确认", needs_input: "需要补充资料", uploading: "正在上传", creating_flow: "正在准备发布", partial: "部分完成", ready: "已完成", pending: "等待开始", queued: "等待开始", running: "进行中", submitting: "正在提交", waiting_confirmation: "等待继续", paused: "已暂停", failed: "需要处理", interrupted: "已中断", completed: "已完成", succeeded: "已完成", cancelled: "已取消", stale: "内容已有变化", not_applicable: "不需要", not_requested: "本次不发布", manual: "逐步制作", reconciliation_required: "正在核对结果", scheduled: "等待计划时间" };
export function workflowStatus(status: string) { return workflowStatusNames[status] || "查看进度"; }
