import { api } from './api';
import type { TaskTarget } from './task-records';
import type { AutomationInput } from './workflow-automation-api';

export type WorkflowSchedule = { mode: 'now' | 'scheduled'; scheduled_at?: string | null; timezone?: string | null; missed_policy?: 'ask' | 'catch_up' };
export type WorkflowPreview = { kind: 'none' | 'avatar_image' | 'avatar_video' | 'channel' | 'cover'; url: string | null; fallback_url?: string | null; fallback_kind?: string | null; channel?: string | null; label: string };
export type WorkflowCard = { id: string; business_number?: string | null; project_id: string; version: number; control_version: number;
  title: string; batch_id: string | null; batch_name: string; state: 'queued' | 'scheduled' | 'running' | 'attention' | 'completed' | 'cancelled'; status: string;
  current_stage: string; stage_label: string; activity_text?: string; stages: { id: string; label: string }[]; completed_stages: number; reason?: string | null;
  schedule: WorkflowSchedule | null; started_at: string | null; created_at: string; updated_at: string; preview: WorkflowPreview;
  source_kind: string; presenter_mode: string | null; aspect: string | null; resume_target: TaskTarget; schedule_actions: string[] };
export type WorkflowPage = { items: WorkflowCard[]; counts: Record<string, number>; batches: { id: string; name: string }[]; next_cursor: number | null; read_at: string };
export type WorkflowBatchResult = { batch: { id: string; group_id?: string; name: string; status: string }; items: { position: number; request_id: string; state: 'accepted' | 'rejected' | 'pending'; id?: string; project_id?: string; business_number?: string; error?: { code: string; message: string } | null }[] };
const base = '/production/runs/automation';
const post = (body: unknown, signal?: AbortSignal): RequestInit => ({ method: 'POST', body: JSON.stringify(body), signal });
export const workflowWorkspaceApi = {
  list: (filters: { query?: string; state?: string; batch_id?: string; before?: number; limit?: number }, signal?: AbortSignal) => {
    const q = new URLSearchParams(); for (const [key, value] of Object.entries(filters)) if (value !== undefined && value !== '') q.set(key, String(value));
    return api<WorkflowPage>(`${base}/workspace?${q}`, { signal });
  },
  snapshots: (ids: string[], signal?: AbortSignal) => api<{ items: WorkflowCard[]; read_at: string }>(`${base}/workspace/status`, post({ ids }, signal)),
  createBatch: (input: { request_id: string; name: string; parent_batch_id?: string; items: AutomationInput[] }, signal?: AbortSignal) => api<WorkflowBatchResult>(`${base}/batches`, post(input, signal ? AbortSignal.any([signal,AbortSignal.timeout(180000)]) : AbortSignal.timeout(180000))),
  batch: (id: string) => api<WorkflowBatchResult>(`${base}/batches/${encodeURIComponent(id)}`),
  schedule: (item: WorkflowCard, schedule: WorkflowSchedule) => api<{ item: WorkflowCard }>(`${base}/workspace/${encodeURIComponent(item.id)}/schedule`, post({ expected_version: item.version, schedule })),
  cancel: (item: WorkflowCard) => api<{ item: WorkflowCard }>(`${base}/workspace/${encodeURIComponent(item.id)}/cancel`, post({ expected_version: item.version })),
};

function creationTime(item: WorkflowCard) {
  const timestamp = Date.parse(item.created_at);
  return Number.isFinite(timestamp) ? timestamp : Number.NEGATIVE_INFINITY;
}

export function mergeWorkflowCards(current: WorkflowCard[], incoming: WorkflowCard[]) {
  const values = new Map(current.map(item => [item.id, item]));
  for (const item of incoming) { const old = values.get(item.id); if (!old || item.version >= old.version) values.set(item.id, item); }
  return [...values.values()].sort((a, b) => {
    const first = creationTime(a), second = creationTime(b);
    return first === second ? 0 : first > second ? -1 : 1;
  });
}

export function matchesWorkflowCard(item: WorkflowCard, query: string, state: string, batch: string) {
  const category = ['queued', 'scheduled'].includes(item.state) ? 'pending' : item.state;
  return (state === 'all' || category === state) && (!batch || item.batch_id === batch)
    && `${item.title} ${item.business_number || ''} ${item.id} ${item.batch_name}`.toLocaleLowerCase().includes(query.trim().toLocaleLowerCase());
}

export function workflowCsvCell(value: string) {
  const safe = /^\s*[=+\-@]/.test(value) || /^[\t\r\n]/.test(value) ? `'${value}` : value;
  return `"${safe.replaceAll('"', '""')}"`;
}
