import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ComponentProps } from 'react';
import { ApiError } from './api';
import { isAuthenticationError } from './feedback-policy';
import type { TaskTarget } from './task-records';
import TaskNumber from './TaskNumber';
import type { WorkflowNotice } from './workflow-navigation';
import WorkflowCardPreview from './WorkflowCardPreview';
import { ProductionModal } from './production/common';
import { workflowWorkspaceApi as service, matchesWorkflowCard, mergeWorkflowCards, workflowCsvCell, type WorkflowCard, type WorkflowPage, type WorkflowSchedule } from './workflow-workspace-api';
import { scheduledInstant } from './workflow-automation-time';
import './workflow-workspace.css';
import './workflow-navigation.css';

const names = { running: '制作中', queued: '排队中', scheduled: '待定时', attention: '待处理', completed: '已完成', cancelled: '已取消' };
const time = (value?: string | null) => value ? new Date(value).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hour12: false }) : '等待开始';
const localValue = (offset = 60) => { const d = new Date(Date.now() + offset * 60000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}T${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };

function OwnedWorkflowWorkspace({ userId, active, notice, onDismissNotice, onCreate, onOpen, onContent, onAuthError }: {
  notice?: WorkflowNotice | null; onDismissNotice?: () => void;
  userId: string; active: boolean; onCreate: () => void; onOpen: (target: TaskTarget, card?: WorkflowCard) => void; onContent?: (number: string) => void; onAuthError: (error: unknown) => void;
}) {
  const [items, setItems] = useState<WorkflowCard[]>([]), [page, setPage] = useState<WorkflowPage | null>(null);
  const [query, setQuery] = useState(''), [state, setState] = useState('all'), [batch, setBatch] = useState('');
  const [selected, setSelected] = useState<Set<string>>(new Set()), [detailId, setDetailId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false), [error, setError] = useState(''), [lastRead, setLastRead] = useState('');
  const [busy, setBusy] = useState(false), [compact, setCompact] = useState(false);
  const [previewRetry, setPreviewRetry] = useState(0);
  const [refreshNonce,setRefreshNonce] = useState(0), [highlight,setHighlight] = useState('');
  const boardScroll=useRef(0), lastOpened=useRef(''), handledNotice=useRef('');
  const [operation, setOperation] = useState<{ kind: 'cancel' | 'schedule'; ids: string[] } | null>(null);
  const [scheduleTime, setScheduleTime] = useState(localValue), [operationError, setOperationError] = useState('');
  const board = useRef<HTMLDivElement>(null), current = useRef(items); current.current = items;
  const scope = useRef({ userId, active, key: '', epoch: 0, mounted: true }); scope.current.userId = userId; scope.current.active = active;
  const inflight = useRef<AbortController | null>(null), readSequence = useRef(0), mutation = useRef(0);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  useEffect(() => { scope.current.mounted=true; return()=>{scope.current.mounted=false;inflight.current?.abort();++readSequence.current;}; }, []);
  const filterKey = JSON.stringify([userId, query, state, batch]); scope.current.key = filterKey;
  const read = useCallback(async (before?: number, refresh = false) => {
    if (!scope.current.mounted || !scope.current.active || document.hidden) return;
    if (refresh && inflight.current) return;
    inflight.current?.abort(); const controller = new AbortController(); inflight.current = controller;
    const seq = ++readSequence.current, owner = scope.current.userId, key = filterKey, epoch = mutation.current;
    const valid = () => scope.current.mounted && !controller.signal.aborted && seq === readSequence.current && owner === scope.current.userId && key === scope.current.key && epoch === mutation.current && scope.current.active;
    setLoading(true);
    try {
      const result = await service.list({ query, state, batch_id: batch, before }, controller.signal);
      if (!valid()) return;
      const loaded = new Set(current.current.map(item => item.id));
      const previousPagesConnected = result.items.some(item => loaded.has(item.id));
      let next = mergeWorkflowCards(before || refresh ? current.current : [], result.items);
      if (!before && notice && !query && state==='all' && !batch && !next.some(item=>notice.ids.includes(item.id))) {
        const restored=await service.snapshots(notice.ids.slice(0,1),controller.signal);if(!valid())return;
        next=mergeWorkflowCards(next,restored.items);
      }
      if (refresh) {
        const fresh = new Set(result.items.map(item => item.id)), older = next.filter(item => !fresh.has(item.id));
        for (let i = 0; i < older.length; i += 200) {
          const ids = older.slice(i, i + 200).map(item => item.id);
          const saved = await service.snapshots(ids, controller.signal); if (!valid()) return;
          const owned = new Set(saved.items.map(item => item.id)); next = next.filter(item => !ids.includes(item.id) || owned.has(item.id));
          next = mergeWorkflowCards(next, saved.items);
        }
      }
      for (const item of next) detailCache.current.set(item.id, item);
      next = next.filter(item => matchesWorkflowCard(item, query, state, batch));
      if (!valid()) return;
      setItems(next); setPage(previous => ({ ...result, next_cursor: refresh && previous && previousPagesConnected ? previous.next_cursor : result.next_cursor }));
      setLastRead(result.read_at); setError('');
    } catch (reason) { if (valid()) { setError('任务状态暂未更新，保留上次读取的结果。'); if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current(reason); } }
    finally { if (inflight.current === controller) { inflight.current = null; setLoading(false); } }
  }, [filterKey, query, state, batch, notice?.token]);
  useEffect(() => {
    current.current=[]; boardScroll.current=0; if(board.current)board.current.scrollTop=0;
    setItems([]); setPage(null); setSelected(new Set()); setDetailId(null); setError(''); setLastRead('');
  }, [filterKey]);
  useEffect(() => {
    if(active)void read(undefined,true);
    return()=>{inflight.current?.abort();inflight.current=null;++readSequence.current;};
  },[active,read,refreshNonce]);
  useLayoutEffect(()=>{
    if(!active||!board.current)return;
    board.current.scrollTop=boardScroll.current;
    const node=[...board.current.querySelectorAll<HTMLElement>('[data-task-id]')].find(node=>node.dataset.taskId===lastOpened.current);
    node?.focus({preventScroll:true});
  },[active]);
  useEffect(()=>{
    if(!notice||!active||handledNotice.current===notice.token)return;
    handledNotice.current=notice.token;mutation.current++;inflight.current?.abort();
    current.current=[];boardScroll.current=0;setItems([]);setPage(null);
    setQuery('');setState('all');setBatch('');setSelected(new Set());setDetailId(null);setRefreshNonce(v=>v+1);
  },[active,notice?.token]);
  const dismissNotice=useRef(onDismissNotice);dismissNotice.current=onDismissNotice;
  useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>dismissNotice.current?.(),8000);return()=>clearTimeout(timer);},[notice?.token]);
  useEffect(()=>{
    if(!active||!notice||highlight===notice.token||!board.current)return;
    const item=items.find(item=>notice.ids.includes(item.id));if(!item)return;
    const node=[...board.current.querySelectorAll<HTMLElement>('[data-task-id]')].find(node=>node.dataset.taskId===item.id);
    if(node){node.scrollIntoView({block:'nearest'});node.focus({preventScroll:true});setHighlight(notice.token);}
  },[active,notice?.token,items,highlight]);
  function openTask(item:WorkflowCard){lastOpened.current=item.id;setDetailId(null);onOpen(item.resume_target,item);}
  function viewTask(item:WorkflowCard){if(item.schedule_actions.length)setDetailId(item.id);else openTask(item);}
  useEffect(() => {
    if (!active) return; let stopped = false; let timer: ReturnType<typeof setTimeout>;
    async function tick() { if (!document.hidden) await read(undefined, true); if (!stopped) timer = setTimeout(() => void tick(), 5000); }
    const visible = () => { clearTimeout(timer); if (!document.hidden) void tick(); };
    timer = setTimeout(() => void tick(), 5000); document.addEventListener('visibilitychange', visible);
    return () => { stopped = true; clearTimeout(timer); document.removeEventListener('visibilitychange', visible); };
  }, [active, read]);
  const detailCache = useRef(new Map<string, WorkflowCard>());
  for (const item of items) detailCache.current.set(item.id, item);
  const detail = items.find(item => item.id === detailId) || (detailId ? detailCache.current.get(detailId) : undefined);
  const pending = items.filter(item => selected.has(item.id) && item.schedule_actions.length > 0);
  const allSelected = Boolean(items.length && items.every(item => selected.has(item.id)));
  async function applyOperation() {
    if (!operation || busy) return;
    let schedule: WorkflowSchedule | undefined;
    if (operation.kind === 'schedule') {
      let date: Date; try {date=new Date(scheduledInstant(scheduleTime,Intl.DateTimeFormat().resolvedOptions().timeZone));} catch(reason) {setOperationError(reason instanceof Error?reason.message:"请选择完整时间。");return;} if (!Number.isFinite(date.getTime()) || date.getTime() <= Date.now()) { setOperationError('请选择未来的开始时间。'); return; }
      schedule = { mode: 'scheduled', scheduled_at: date.toISOString(), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, missed_policy: 'ask' };
    }
    setBusy(true); setOperationError(''); mutation.current++; inflight.current?.abort();
    const failures: string[] = []; const changed: WorkflowCard[] = []; const owner=scope.current.userId;
    for (const id of operation.ids) { if(!scope.current.mounted||!scope.current.active||scope.current.userId!==owner)break; const item = current.current.find(value => value.id === id); if (!item) continue;
      try { changed.push((operation.kind === 'cancel' ? await service.cancel(item) : await service.schedule(item, schedule!)).item); }
      catch (reason) { failures.push(`${item.title}：${reason instanceof Error ? reason.message : '状态已变化，请刷新后重试。'}`); }
    }
    setItems(previous => mergeWorkflowCards(previous, changed)); setBusy(false);
    if (failures.length) setOperationError(failures.join('\n')); else { setOperation(null); setSelected(new Set()); }
    void read(undefined, true);
  }
  async function startNow(item: WorkflowCard) {
    if (busy) return; setBusy(true); mutation.current++; inflight.current?.abort();
    try { const result = await service.schedule(item, { mode: 'now' }); setItems(previous => mergeWorkflowCards(previous, [result.item])); }
    catch (reason) { setError(reason instanceof Error ? reason.message : '任务状态已变化，请刷新后重试。'); }
    finally { setBusy(false); void read(undefined, true); }
  }
  function exportTasks() {
    const rows = [['任务编号', '内容', '批次', '状态', '计划开始', '实际开始'], ...items.map(item => [item.business_number || item.id, item.title, item.batch_name, names[item.state], item.schedule?.scheduled_at || '', item.started_at || ''])];
    const blob = new Blob(['\uFEFF' + rows.map(row => row.map(workflowCsvCell).join(',')).join('\r\n')], { type: 'text/csv;charset=utf-8' });
    const url = URL.createObjectURL(blob), a = document.createElement('a'); a.href = url; a.download = '制作任务清单.csv'; a.click(); setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <section className={`workflow-workspace${compact ? ' ww-compact' : ''}`} aria-label="爆款流水线任务总览">
    <header className="ww-heading"><div><h1>爆款流水线</h1><p>把内容安排好，制作进度随时可见。</p></div><button type="button" className="primary" onClick={onCreate}>＋ 新建制作</button></header>
    {notice && <div className="ww-arranged" role="status"><span>{notice.message}</span><button type="button" className="text-button" aria-label="关闭制作安排提示" onClick={onDismissNotice}>关闭</button></div>}
    <div className="ww-toolbar"><nav aria-label="任务状态">{[['all', '全部'], ['running', '制作中'], ['pending', '待开始'], ['attention', '待处理'], ['completed', '已完成']].map(([id, label]) => <button key={id} type="button" aria-pressed={state === id} onClick={() => setState(id)}>{label}<small>{page?.counts[id] ?? 0}</small></button>)}</nav><input aria-label="搜索内容或任务编号" placeholder="搜索内容或任务编号" value={query} onChange={e => setQuery(e.target.value)} /><button type="button" className="text-button" onClick={exportTasks}>导出清单</button></div>
    <div className="ww-subtoolbar"><label><input type="checkbox" checked={allSelected} onChange={e => setSelected(previous => { const next = new Set(previous); items.forEach(item => e.target.checked ? next.add(item.id) : next.delete(item.id)); return next; })} />全选</label><select aria-label="批次筛选" value={batch} onChange={e => setBatch(e.target.value)}><option value="">全部批次</option>{page?.batches.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select><span>{items.length} 条任务</span><div><button type="button" className="text-button" onClick={() => setCompact(v => !v)}>{compact ? '舒适卡片' : '紧凑卡片'}</button><button type="button" className="text-button" onClick={() => {setPreviewRetry(v=>v+1);void read(undefined, true);}} disabled={loading}>{loading ? '更新中…' : '刷新'}</button><small>{lastRead ? `${time(lastRead)} 更新` : '每5秒自动更新'}</small></div></div>
    {error && <p className="ww-error" role="status">{error}<button type="button" className="text-button" onClick={() => void read(undefined, true)}>重试</button></p>}
    <div className="ww-board" ref={board} onScroll={event=>{boardScroll.current=event.currentTarget.scrollTop;}}><div className="ww-grid">{items.map(item => <article tabIndex={-1} className={`ww-card ${selected.has(item.id) ? 'ww-selected' : ''}${notice?.ids.includes(item.id)?' ww-highlight':''}`} data-task-id={item.id} data-state={item.state} key={item.id}>
      <header><input type="checkbox" aria-label={`选择 ${item.title}`} checked={selected.has(item.id)} onChange={e => setSelected(previous => { const next = new Set(previous); e.target.checked ? next.add(item.id) : next.delete(item.id); return next; })} /><TaskNumber label="任务编号" value={item.business_number || item.id} /></header>
      <div className="ww-card-head"><button type="button" className="ww-cover-open" onClick={() => viewTask(item)} aria-label={`查看${item.title}的预览`}><WorkflowCardPreview preview={item.preview} title={item.title} retryToken={previewRetry} /></button><div><small>{item.batch_name || '独立制作'}</small><button type="button" className="ww-card-title" onClick={() => viewTask(item)}>{item.title}</button><p>{item.source_kind === 'step_by_step' ? '逐步制作' : item.source_kind === 'url' ? '视频链接' : '已有稿件'}{item.aspect && (item.aspect === 'landscape' ? ' · 横屏' : ' · 竖屏')}</p></div></div>
      <div className="ww-card-status"><strong>{names[item.state]}{item.state === 'running' ? ` · ${item.stage_label}` : ''}</strong>{item.stages.length > 0 && ['running', 'completed'].includes(item.state) && <span className="ww-stage-count">已完成 {item.completed_stages}/{item.stages.length} 步</span>}</div>
      {item.stages.length > 0 && ['running', 'completed'].includes(item.state) && <div className="ww-stages" aria-label={`已完成 ${item.completed_stages} 个阶段`}>{item.stages.map((s, i) => <span key={s.id} className={i < item.completed_stages ? 'done' : item.state === 'running' && s.id === item.current_stage ? 'current' : ''} />)}</div>}
      <p className="ww-card-note">{item.reason || (item.state === 'scheduled' ? '到时自动进入制作队列' : item.state === 'queued' ? '等待开始制作' : item.state === 'completed' ? '成片、标题和封面已保存' : item.state === 'running' ? item.activity_text || `正在${item.stage_label}` : '已有结果与任务记录保留')}</p>
      <footer><div>{time(item.schedule?.mode === 'scheduled' && !item.started_at ? item.schedule.scheduled_at : item.started_at || item.created_at)}<small>{item.state === 'scheduled' ? '计划开始' : item.started_at ? '实际开始' : '创建时间'}</small></div><button type="button" className="secondary" onClick={() => viewTask(item)}>{item.state === 'completed' ? '查看成片' : item.state === 'scheduled' ? '查看安排' : item.state === 'attention' ? '处理问题' : '查看进度'} →</button></footer>
    </article>)}</div>{!items.length && <div className="ww-empty"><h2>{loading ? '正在读取任务…' : query || state !== 'all' || batch ? '没有匹配的任务' : '从第一批内容开始'}</h2><p>{loading ? '请稍候。' : '添加视频链接或已有稿件，安排立即或定时制作。'}</p>{!loading && <button type="button" className="primary" onClick={onCreate}>新建制作</button>}</div>}{page?.next_cursor && <button type="button" className="secondary ww-more" disabled={loading} onClick={() => void read(page.next_cursor!)}>加载更多任务</button>}</div>
    <p className="ww-footnote">每5秒自动更新状态；切换页面后任务继续由本机后台推进。定时开始需要电脑开机、工作台后台运行。</p>
    {selected.size > 0 && <div className="ww-bulk"><strong>已选 {selected.size} 条</strong><button type="button" className="secondary" disabled={!pending.length} onClick={() => { setScheduleTime(localValue()); setOperationError(''); setOperation({ kind: 'schedule', ids: pending.map(i => i.id) }); }}>调整开始时间</button><button type="button" className="text-button" disabled={!pending.length} onClick={() => { setOperationError(''); setOperation({ kind: 'cancel', ids: pending.map(i => i.id) }); }}>取消 {pending.length} 条待开始任务</button><button type="button" className="text-button" onClick={() => setSelected(new Set())}>清除选择</button></div>}
    {detail && active && <ProductionModal title={detail.title} onClose={() => setDetailId(null)}><div className="ww-detail"><TaskNumber label="任务编号" value={detail.business_number || detail.id} /><WorkflowCardPreview preview={detail.preview} title={detail.title} retryToken={previewRetry} /><h3>{names[detail.state]} · {detail.stage_label}</h3>{detail.reason && <p role="status">{detail.reason}</p>}<ol>{detail.stages.map((stage, i) => <li key={stage.id}>{stage.label}<span>{i < detail.completed_stages ? '已完成' : stage.id === detail.current_stage && detail.state === 'running' ? '进行中' : '等待开始'}</span></li>)}</ol><div className="ww-detail-actions">{onContent && detail.business_number && <button type="button" className="text-button" onClick={() => {setDetailId(null);onContent(detail.business_number!);}}>在内容中心查看</button>}{detail.schedule_actions.length > 0 ? <><button type="button" className="secondary" disabled={busy} onClick={() => { setOperationError(''); setOperation({ kind: 'schedule', ids: [detail.id] }); }}>修改时间</button><button type="button" className="secondary" disabled={busy} onClick={() => { setOperationError(''); setOperation({ kind: 'cancel', ids: [detail.id] }); }}>取消任务</button><button type="button" className="primary" disabled={busy} onClick={() => void startNow(detail)}>现在开始</button></> : <button type="button" className="primary" onClick={() => openTask(detail)}>打开完整制作进度</button>}</div></div></ProductionModal>}
    {operation && active && <ProductionModal title={operation.kind === 'cancel' ? `取消 ${operation.ids.length} 条待开始任务？` : `调整 ${operation.ids.length} 条任务的开始时间`} onClose={() => { if (!busy) setOperation(null); }}><div className="ww-operation"><p>{operation.kind === 'cancel' ? '取消后保留任务编号和记录。已经开始制作的任务不会由此取消。' : '按新的时间开始制作，原任务编号保持不变。'}</p>{operation.kind === 'schedule' && <label>开始时间<input type="datetime-local" value={scheduleTime} onChange={e => { setScheduleTime(e.target.value); setOperationError(''); }} /><small>跟随这台电脑的时区</small></label>}{operationError && <p className="ww-error" role="alert">{operationError}</p>}<button type="button" className="primary" disabled={busy} onClick={() => void applyOperation()}>{busy ? '正在保存…' : operation.kind === 'cancel' ? '取消这些任务' : '保存安排'}</button></div></ProductionModal>}
  </section>;
}

export default function WorkflowWorkspace(props: ComponentProps<typeof OwnedWorkflowWorkspace>) { return <OwnedWorkflowWorkspace {...props} key={props.userId} />; }
