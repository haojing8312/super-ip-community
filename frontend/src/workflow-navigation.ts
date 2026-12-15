import type { WorkflowExecution } from './workflow-execution-api';
import type { WorkflowBatchResult } from './workflow-workspace-api';

export type WorkflowArrangement = { ids: string[]; count: number; batchId?: string };
export type WorkflowNotice = WorkflowArrangement & { token: string; message: string };
export type WorkflowTaskIdentity = { id: string; projectId: string; title: string; number: string; status: string; completed: boolean; generationOnly: boolean };

export function workflowTaskIdentity(execution: WorkflowExecution | null | undefined, title = ''): WorkflowTaskIdentity | null {
  return execution ? { id: execution.id, projectId: execution.project_id, title: title || '当前制作任务', number: execution.business_number || execution.id,
    status: execution.goal_completed ? 'completed' : execution.status, completed: Boolean(execution.goal_completed), generationOnly: execution.goal === 'generate_only' } : null;
}

/** A partially admitted batch stays editable; recovery includes earlier accepted rows. */
export function arrangedBatch(rows: { id: string; state?: string; runId?: string }[], pendingIds: string[], result: WorkflowBatchResult): WorkflowArrangement | null {
  const applied = rows.map(row => {
    const position = pendingIds.indexOf(row.id), saved = position < 0 ? undefined : result.items.find(item => item.position === position);
    return saved ? { state: saved.state, runId: saved.id } : row;
  });
  if (!applied.length || applied.some(row => row.state !== 'accepted' || !row.runId)) return null;
  return { ids: [...new Set(applied.map(row => row.runId!))], count: applied.length, batchId: result.batch.group_id || result.batch.id };
}
