import { useEffect, useRef, useState, type ComponentProps } from 'react';
import { api } from './api';
import { isAuthenticationError } from './feedback-policy';
import Setup from './WorkflowAutomationSetup';
import Composer from './WorkflowTaskComposer';
import type { WorkflowArrangement } from './workflow-navigation';
import { draftStorageKey } from './localDraft';
import { normalizeWorkflowSetupDraft } from './workflow-automation-setup-draft';
import { ProductionModal } from './production/common';

export type WorkflowDraftIdentity = { id: string; business_number: string; created_at: string };
type Saved = { kind: string; task?: WorkflowDraftIdentity; title: string; updatedAt: number; pending: boolean; batch?: boolean };
const kindFor = (id: string) => `workflow-batch-task:${id}`;
const singleKindFor = (id: string) => `workflow-automation-task:${id}`;
function sharedConfigurationKind(userId: string, task?: WorkflowDraftIdentity) {
  try { return task && localStorage.getItem(draftStorageKey(userId, singleKindFor(task.id))) ? singleKindFor(task!.id) : undefined; }
  catch { return undefined; }
}

export function savedWorkflowDrafts(userId: string): Saved[] {
  const prefix = draftStorageKey(userId, '');
  const result: Saved[] = [];
  const claimedBySingle = new Set<string>(), claimedByBatch = new Set<string>();
  for (let i = 0; i < localStorage.length; i++) {
    const key = localStorage.key(i)!;
    if (!key.startsWith(prefix)) continue;
    const kind = key.slice(prefix.length);
    if (kind.startsWith('workflow-batch-task:') && kind.endsWith(':configuration')) continue;
    const batch = kind.startsWith('workflow-batch-task:');
    if (!batch && kind !== 'workflow-automation-setup-v2' && !kind.startsWith('workflow-automation-task:')) continue;
    try {
      const envelope = JSON.parse(localStorage.getItem(key)!);
      if (envelope.version !== 1) continue;
      if (batch) { const value = envelope.value; const task = value?.task as WorkflowDraftIdentity | undefined; if (!task?.id || kind !== kindFor(task.id) || !Array.isArray(value.rows)) continue; if (value.pending || value.rows.some((row: {state?: string}) => row?.state === 'accepted')) claimedByBatch.add(task.id); if (value.submitted) continue; result.push({ kind, task, title: value.name || `${value.rows.length}条内容的制作安排`, updatedAt: envelope.updatedAt, pending: !!value.pending, batch: true }); continue; }
      const value = normalizeWorkflowSetupDraft(envelope.value);
      if (!value || envelope.version !== 1) continue;
      const task = value.task as WorkflowDraftIdentity | undefined;
      if (kind !== 'workflow-automation-setup-v2' && (!task?.id || kind !== `workflow-automation-task:${task.id}` || typeof task.business_number !== 'string')) continue;
      if (task && (value.submittedRunId || value.pending)) claimedBySingle.add(task.id);
      if (value.submittedRunId) continue;
      result.push({ kind, task, title: String(value.title || value.url || '未填写内容').slice(0, 90), updatedAt: envelope.updatedAt, pending: !!value.pending });
    } catch { /* Malformed history stays in storage and never overwrites a new task. */ }
  }
  return result.filter(item => !item.task || item.pending || (item.batch ? !claimedBySingle.has(item.task.id) : !claimedByBatch.has(item.task.id))).sort((a, b) => b.updatedAt - a.updatedAt);
}

export default function WorkflowAutomationEntry(props: ComponentProps<typeof Setup> & { onArranged?: (value: WorkflowArrangement) => void }) {
  const request = useRef(crypto.randomUUID());
  const selectionEpoch = useRef(0);
  const [selected, setSelected] = useState<{ kind: string; task?: WorkflowDraftIdentity; batch?: boolean } | null>(null);
  const [attempt, setAttempt] = useState(0), [error, setError] = useState('');
  const [history, setHistory] = useState<Saved[] | null>(null);
  useEffect(() => {
    let current = true;
    const epoch = ++selectionEpoch.current;
    setError('');
    void api<{ draft: WorkflowDraftIdentity }>('/production/runs/automation/drafts', {
      method: 'POST', body: JSON.stringify({ request_id: request.current }),
    }).then(({ draft }) => { if (current && epoch === selectionEpoch.current) setSelected({ kind: singleKindFor(draft.id), task: draft }); })
      .catch(reason => { if (current && epoch === selectionEpoch.current) { setError(reason instanceof Error ? reason.message : '新任务暂未建立，请重试。'); if (isAuthenticationError(reason)) props.onAuthError(reason); } });
    return () => { current = false; };
  }, [attempt, props.userId]);
  function openHistory() {
    try { setHistory(savedWorkflowDrafts(props.userId)); }
    catch { setError('草稿记录暂时无法读取，当前输入仍保留。'); }
  }
  return <>
    {selected ? selected.batch ? <Composer {...props} key={`${props.userId}:${selected.kind}`} task={selected.task} draftKind={selected.kind} configurationDraftKind={sharedConfigurationKind(props.userId,selected.task)} onSingle={selected.task ? () => setSelected({kind:singleKindFor(selected.task!.id),task:selected.task}) : undefined} onDrafts={openHistory}/> : <Setup {...props} key={`${props.userId}:${selected.kind}`} task={selected.task} draftKind={selected.kind} onBatch={selected.task ? () => setSelected({kind:kindFor(selected.task!.id),task:selected.task,batch:true}) : undefined} onDrafts={openHistory}/>
      : <section className="wa-setup"><h2>开始新任务</h2><p role="status">{error || '正在建立新的任务编号…'}</p>{error && <button type="button" className="primary" onClick={() => setAttempt(n => n + 1)}>重试建立新任务</button>}<button type="button" className="secondary" onClick={props.onClose}>返回当前任务</button><button type="button" className="secondary" onClick={openHistory}>草稿记录</button></section>}
    {selected && error && <p role="alert">{error}</p>}
    {history && <ProductionModal title="继续已保存草稿" wide onClose={() => setHistory(null)}><p>这里恢复原来的任务编号和输入；已开始制作的任务请从任务管理打开。</p>{history.length ? history.map(item => <button type="button" className="wa-saved-draft" key={item.kind} onClick={() => { ++selectionEpoch.current; setSelected(item); setHistory(null); }}><strong>{item.task?.business_number || '旧版草稿'}</strong><span>{item.title}</span><small>{item.pending ? '提交结果待确认 · 继续核对原请求' : '继续编辑'}</small></button>) : <p>暂无可继续的草稿。</p>}</ProductionModal>}
  </>;
}
