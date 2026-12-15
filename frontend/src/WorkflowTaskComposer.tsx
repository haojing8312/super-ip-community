import { useEffect, useRef, useState, type ComponentProps } from 'react';
import { api, ApiError, type CreationListItem, type VideoDownloadJob, type VideoSource } from './api';
import { isAuthenticationError } from './feedback-policy';
import { useLocalDraft } from './localDraft';
import { useConfirmDialog } from './ConfirmDialog';
import Setup from './WorkflowAutomationSetup';
import TaskNumber from './TaskNumber';
import { workflowAutomationApi, type AutomationInput, type AutomationSource } from './workflow-automation-api';
import { workflowWorkspaceApi, type WorkflowBatchResult, type WorkflowSchedule } from './workflow-workspace-api';
import type { VideoAspect } from "./video-aspect";
import { editEffectsApi } from "./edit-effects-api";
import { templateAspects } from "./template-browser-model";
import { quickProductionApi, type PresetOptions } from './quick-production-api';
import { scheduledInstant } from './workflow-automation-time';
import { arrangedBatch, type WorkflowArrangement } from './workflow-navigation';
import './workflow-batch.css';

type Row = { id: string; title: string; source: AutomationSource; aspect?: VideoAspect; settingsRevision?:number; override?: Pick<AutomationInput,'preset'|'editing'|'execution'>; requestId: string; sourceRequestId: string; consentId: string; presetRequestId: string; signature?: string; state?: string; error?: string; businessNumber?: string; runId?: string; expectedPoints?: string };
type Pending = { request_id: string; name: string; parent_batch_id?: string; items: AutomationInput[]; rowIds: string[] };
type Value = { task?: { id: string; business_number: string; created_at: string }; rows: Row[]; links: string; title: string; body: string; name: string; when: 'now' | 'scheduled'; at: string; missed: 'ask' | 'catch_up'; pending?: Pending; rootBatchId?: string; submitted?: boolean };
const dateValue = () => { const d = new Date(Date.now() + 3600000); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}T${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
const newRow = (source: AutomationSource, title: string): Row => ({ id: crypto.randomUUID(), title, source, requestId: crypto.randomUUID(), sourceRequestId: crypto.randomUUID(), consentId: crypto.randomUUID(), presetRequestId: crypto.randomUUID() });
function valid(value: unknown): value is Value { const v = value as Value; return Boolean(v && typeof v === 'object' && Array.isArray(v.rows) && v.rows.every(r => r && typeof r.id === 'string' && typeof r.title === 'string' && typeof r.requestId === 'string' && (r.aspect === undefined || r.aspect === 'landscape' || r.aspect === 'portrait')
    && (!r.override || (r.override.preset?.id && Number.isInteger(r.override.preset.version) && Array.isArray(r.override.editing?.effect_ids) && ['local','cloud'].includes(r.override.execution)))
    && r.source && ['url', 'text', 'creation'].includes(r.source.kind)) && ['now', 'scheduled'].includes(v.when) && typeof v.at === 'string' && typeof v.name === 'string'); }
function pause(signal: AbortSignal, ms = 1000) { return new Promise<void>((resolve, reject) => { if (signal.aborted) { reject(new DOMException('已停止读取', 'AbortError')); return; } const aborted = () => { clearTimeout(timer); reject(new DOMException('已停止读取', 'AbortError')); }; const timer = setTimeout(() => { signal.removeEventListener('abort', aborted); resolve(); }, ms); signal.addEventListener('abort', aborted, { once: true }); }); }

export default function WorkflowTaskComposer(props: ComponentProps<typeof Setup> & { onSingle?: () => void; onArranged?: (value: WorkflowArrangement) => void; configurationDraftKind?: string }) {
  const { userId, active, task, draftKind, onAuthError } = props;
  const draft = useLocalDraft<Value>({ userId, kind: draftKind || 'workflow-batch-new', initialValue: () => ({ task, rows: [], links: '', title: '', body: '', name: '', when: 'now', at: dateValue(), missed: 'ask' }), validate: valid });
  const value = draft.value, latest = useRef(value); latest.current = value;
  const scope = useRef({ userId, active, mounted: true }); scope.current.userId=userId;scope.current.active=active;
  const [step, setStep] = useState(1), [sourceMode, setSourceMode] = useState<'url' | 'text' | 'creation'>('url');
  const [editingRow, setEditingRow] = useState<string | null>(null);
  const [scripts, setScripts] = useState<CreationListItem[]>([]), [scriptError, setScriptError] = useState('');
  const [busy, setBusy] = useState(false), [error, setError] = useState(''), [progress, setProgress] = useState('');
  const controller = useRef<AbortController | null>(null), config = useRef<AutomationInput | null>(null);
  const confirm = useConfirmDialog(active);
  useEffect(()=>{scope.current.mounted=true;return()=>{scope.current.mounted=false;controller.current?.abort();};},[]);
  useEffect(() => { if (!active) controller.current?.abort(); return () => controller.current?.abort(); }, [active, userId]);
  useEffect(() => { if (!active || sourceMode !== 'creation') return; const c = new AbortController();
    void api<{ items: CreationListItem[] }>('/creations', { signal: c.signal }).then(r => { if (!c.signal.aborted) setScripts(r.items.filter(i => i.status === 'approved' && i.current_revision !== null)); }).catch(reason => { if (!c.signal.aborted) { setScriptError('已保存稿件暂时无法读取，可粘贴完整正文。'); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }); return () => c.abort();
  }, [active, userId, sourceMode]);
  const locked = busy || Boolean(value.pending) || draft.status.state === 'conflict' || draft.status.state === 'error';
  function updateRow(id: string, changes: Partial<Row>) { draft.update(before => ({ ...before, rows: before.rows.map(row => row.id === id && row.state !== 'accepted' ? { ...row, ...changes, state: undefined, error: undefined, signature: undefined } : row) })); }
  function addLinks() {
    const entries = value.links.split('\n').map(s => s.trim()).filter(Boolean), found: Row[] = [], seen = new Set(value.rows.filter(r => r.source.kind === 'url').map(r => (r.source as { url: string }).url));
    const invalid: number[] = [];
    entries.forEach((line, index) => { try { const match = line.match(/https?:\/\/[^\s]+/); const u = new URL((match?.[0] || line).replace(/[，。！、）)]+$/, '')); if (!['http:', 'https:'].includes(u.protocol)) throw Error(); if (!seen.has(u.href)) { seen.add(u.href); found.push(newRow({ kind: 'url', url: u.href }, `参考视频 ${value.rows.length + found.length + 1}`)); } } catch { invalid.push(index + 1); } });
    if (value.rows.length + found.length > 100) { setError('每批最多添加100条内容，请分批安排。'); return; }
    draft.update(before => ({ ...before, rows: [...before.rows, ...found], links: invalid.length ? entries.filter((_, i) => invalid.includes(i + 1)).join('\n') : '' }));
    setError(invalid.length ? `有 ${invalid.length} 行链接格式不完整，已保留在输入框中，请检查。` : '');
  }
  function addText() { if (!value.title.trim() || !value.body.trim()) { setError('请填写标题和完整稿件。'); return; } if (value.rows.length >= 100) { setError('每批最多添加100条内容。'); return; } draft.update(before => ({ ...before, rows: [...before.rows, newRow({ kind: 'text', title: before.title.trim(), body: before.body }, before.title.trim())], title: '', body: '' })); setError(''); }
  async function submitPending(pending: Pending, signal: AbortSignal) {
    if (signal.aborted || !scope.current.mounted || !scope.current.active || scope.current.userId!==userId) return;
    const result = await workflowWorkspaceApi.createBatch({ request_id: pending.request_id, name: pending.name, parent_batch_id: pending.parent_batch_id, items: pending.items },signal);
    if (signal.aborted || scope.current.userId !== userId || !scope.current.active) return;
    const arranged = arrangedBatch(latest.current.rows, pending.rowIds, result);
    draft.update(before => ({ ...before, pending: undefined, rootBatchId:result.batch.group_id||result.batch.id, name:result.batch.name, rows: before.rows.map(row => {
      const position = pending.rowIds.indexOf(row.id), saved = result.items.find(i => i.position === position); return saved ? { ...row, state: saved.state, error: saved.error?.message, runId: saved.id, businessNumber: saved.business_number } : row;
    }), submitted: result.items.every(i => i.state === 'accepted') && before.rows.every(row => row.state === 'accepted' || pending.rowIds.includes(row.id)) }));
    if (arranged) { if (props.onArranged) props.onArranged(arranged); else props.onClose(); }
    else { setStep(1); setError(`本次已安排 ${result.items.filter(item=>item.state==='accepted').length} 条，${result.items.filter(item=>item.state!=='accepted').length} 条需要处理。已安排的任务继续制作，请只修改未安排的内容。`); }
  }
  async function arrange(common: AutomationInput) {
    if (busy || !scope.current.mounted || !scope.current.active || scope.current.userId!==userId) return; const owner = userId, c = new AbortController(); controller.current?.abort(); controller.current = c;
    const current = () => !c.signal.aborted && scope.current.mounted && scope.current.userId === owner && scope.current.active;
    setBusy(true); setError('');
    try {
      if (latest.current.pending) { setProgress('正在核对原来的制作安排…'); await submitPending(latest.current.pending, c.signal); return; }
      const rows = latest.current.rows.filter(row => row.state !== 'accepted'); if (!rows.length) { props.onClose(); return; }
      if(rows.some(row=>!row.title.trim()))throw new Error('请填写每条内容的任务名称，再安排制作。');
      let schedule: WorkflowSchedule = { mode: 'now' };
      if (latest.current.when === 'scheduled') { const d = new Date(scheduledInstant(latest.current.at,Intl.DateTimeFormat().resolvedOptions().timeZone)); if (!Number.isFinite(d.getTime()) || d.getTime() <= Date.now()) throw new Error('请选择未来的开始时间。'); schedule = { mode: 'scheduled', scheduled_at: d.toISOString(), timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, missed_policy: latest.current.missed }; }
      const overrides = rows.some(row => row.aspect && !row.override);
      const [batchPreset, templateCatalog] = overrides ? await Promise.all([
        quickProductionApi.preset(common.preset.id), editEffectsApi.catalog(true, true),
      ]) : [undefined, undefined];
      if (batchPreset && batchPreset.preset.version !== common.preset.version) throw new Error("本批方案已更新，请重新选择。");
      let rate: string | null = null;
      if (rows.some(row => row.source.kind === 'url')) rate = (await api<{ points_per_minute: string }>('/speech/pricing', { signal: c.signal })).points_per_minute;
      if (rate && (!current() || !await confirm({ title: `确认安排 ${rows.length} 条制作`, message: '按本次所选声音、形象和剪辑设置分别制作，标题与封面完成后结束。',
        summary: [{ label: '开始时间', value: schedule.mode === 'scheduled' ? new Date(schedule.scheduled_at!).toLocaleString('zh-CN', { hour12: false }) : '立即进入制作队列' }],
        note: "按所选流程连续制作，配音与口型合成使用超级 IP API 时按各步报价消耗资源站积分。其他服务也可能收费，部分功能需临时上传素材至 RunningHub。", confirmLabel: '确认并安排制作', cancelLabel: '返回修改', signal: c.signal }))) return;
      config.current = common;
      const prepared: { row: Row; input: AutomationInput; expected?: string | number | null }[] = [], failures = new Map<string, string>();
      let next = 0, completed = 0;
      async function worker() { while (current()) { const position = next++; if (position >= rows.length) return; const original = rows[position];
        const signature = JSON.stringify({ source: original.source, aspect: original.aspect, override: original.override, title: original.title, preset: common.preset, editing: common.editing, direction: common.direction, execution: common.execution, schedule });
        const row = original.signature === signature ? original : { ...original, signature, requestId: crypto.randomUUID(), presetRequestId: crypto.randomUUID() };
        draft.update(before => ({ ...before, rows: before.rows.map(item => item.id === row.id ? { ...row, state: 'preparing', error: undefined } : item) }));
        try {
          let input: AutomationInput = { ...structuredClone(common), ...structuredClone(row.override || {}), request_id: row.requestId, source: row.source, task_title: row.title, schedule, draft_id: original.id === latest.current.rows[0]?.id && latest.current.rows[0]?.state !== 'accepted' ? task?.id : undefined };
          delete input.estimate_id;
          if (row.aspect && !row.override) {
            const aspect = row.aspect;
            const matches = input.editing.effect_ids.every(id => templateCatalog?.items.some(item => item.id === id && templateAspects(item).includes(aspect)));
            if (!matches || !batchPreset) throw new Error("本条成片比例与模板不匹配，请点击“设置本条形象和模板”。");
            const options: PresetOptions = {...batchPreset.preset.options, video_aspect:aspect};
            const created = await quickProductionApi.createPreset({request_id:row.presetRequestId,name:"本条制作方案",scope:"task",options});
            input.preset = {id:created.preset.id,version:created.preset.version};
          }
          if (row.source.kind === 'url') {
            let job = (await workflowAutomationApi.prepareSource({ request_id: row.sourceRequestId, source_input: row.source.url }, c.signal)).download;
            while (current() && ['queued', 'running'].includes(job.status)) { await pause(c.signal); job = (await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(job.id)}`, { signal: c.signal })).job; }
            if (!current()) return;
            if (job.status !== 'succeeded' || !job.video_source_id) throw new Error(job.error?.message || '参考视频未能读取，请检查链接或提供完整稿件。');
            const source = (await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(job.video_source_id)}`, { signal: c.signal })).source;
            await api('/speech/source-consents', { method: 'POST', signal: c.signal, body: JSON.stringify({ source_id: source.id, request_id: row.consentId, accepted_rate: rate }) });
          }
          let plan = await workflowAutomationApi.estimate(input, c.signal);
          while (current() && plan.status === 'preparing') { await pause(c.signal, 1500); plan = await workflowAutomationApi.readEstimate(plan.estimate_id, c.signal); }
          if (!current()) return;
          if (!plan.ready || !plan.authorization) throw new Error(plan.issues[0]?.message || plan.notices[0] || '本条内容需要处理，请核对后继续。');
          input = { ...input, authorization: plan.authorization, estimate_id: plan.estimate_id };
          const checked = await workflowAutomationApi.preflight(input, c.signal); if (!checked.ready) throw new Error(checked.issues[0]?.message || '本条制作设置需要检查。');
          prepared.push({ row, input, expected: plan.expected_points });
          draft.update(before => ({ ...before, rows: before.rows.map(item => item.id === row.id ? { ...item, state: 'ready', error: undefined, expectedPoints: plan.expected_points == null ? undefined : String(plan.expected_points) } : item) }));
        } catch (reason) { if (!current()) return; if (reason instanceof ApiError && isAuthenticationError(reason)) { onAuthError(reason); c.abort(); return; } const message = reason instanceof Error ? reason.message : '本条内容暂未准备好。'; failures.set(row.id, message); draft.update(before => ({ ...before, rows: before.rows.map(item => item.id === row.id ? { ...item, state: 'rejected', error: message } : item) })); }
        finally { completed++; if (current()) setProgress(`已检查 ${completed}/${rows.length} 条内容`); }
      } }
      await Promise.all(Array.from({ length: Math.min(3, rows.length) }, () => worker()));
      if (!current()) return;
      if (!prepared.length) { setStep(1); throw new Error('本批内容尚未安排，请根据每条提示处理后继续。'); }
      if (!rate) {
        const known = prepared.filter(p=>p.expected!=null&&Number.isFinite(Number(p.expected)));
        const total = known.reduce((sum,p)=>sum+Number(p.expected),0);
        const allKnown = known.length===prepared.length;
        if (!await confirm({ title:`确认安排 ${prepared.length} 条制作`, message:'按本次选择分别完成声音、视频、剪辑、标题与封面。',
          summary:[{label:'开始时间',value:schedule.mode==='scheduled'?new Date(schedule.scheduled_at!).toLocaleString('zh-CN',{hour12:false}):'立即进入制作队列'}],
          note:'使用你配置的服务账号，可能产生费用；失败后的新增付费重试需另行确认。',confirmLabel:'确认并安排制作',cancelLabel:'返回修改',signal:c.signal })) return;
      }
      const pending: Pending = { request_id: crypto.randomUUID(), parent_batch_id:latest.current.rootBatchId, name: latest.current.name.trim() || '批量制作', items: prepared.map(p => p.input), rowIds: prepared.map(p => p.row.id) };
      if (!draft.update(before => ({ ...before, pending }))) throw new Error('本批安排暂未保存，请重试。');
      setProgress('正在保存本批制作安排…'); await submitPending(pending, c.signal);
      if (failures.size) { setStep(1); setError('部分内容未安排，已安排的任务会继续制作。请处理对应提示后再安排剩余内容。'); }
    } catch (reason) { if (current()) { setError(reason instanceof Error ? reason.message : '本批制作安排尚未确认，请核对原安排。'); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }
    finally { if (scope.current.userId === owner) { setBusy(false); setProgress(''); } }
  }
  const editing = value.rows.find(row => row.id === editingRow && row.state !== 'accepted');
  if (editing && !locked) return <Setup {...props} key={editing.id} configurationOnly rowTitle={editing.title} initialAspect={editing.aspect}
    draftKind={`${draftKind || "workflow-batch"}:row:${editing.id}:${editing.settingsRevision || 0}`}
    batchHasUrls={editing.source.kind === 'url'} onClose={()=>setEditingRow(null)} onConfigure={async (input,aspect)=>{
      updateRow(editing.id,{aspect,override:{preset:input.preset,editing:input.editing,execution:input.execution}});
      setEditingRow(null);
    }} />;
  return <section className="workflow-batch-composer" aria-label="批量制作设置"><header className="wb-heading"><div><span>新建制作 · {step}/2</span><h2>{step === 1 ? '先把内容放进来' : '安排这一批制作'}</h2></div><div>{props.onSingle && <button type="button" className="text-button" disabled={locked || value.rows.some(row=>row.state==='accepted')} onClick={props.onSingle}>返回一键成片</button>}{props.onDrafts && <button type="button" className="text-button" disabled={locked} onClick={props.onDrafts}>草稿记录</button>}<button type="button" className="text-button" disabled={busy} onClick={props.onClose}>返回任务总览</button></div></header>
    {error && <p className="wb-error" role="alert">{error}</p>}{progress && <p className="wb-progress" role="status">{progress}</p>}
    {value.pending && <p role="status" className="wb-error">上次安排结果尚未确认，核对完成前保留本批内容。<button type="button" className="secondary" disabled={busy} onClick={() => void arrange(config.current || {} as AutomationInput)}>继续核对原安排</button></p>}
    {step === 1 ? <><fieldset disabled={locked} className="wb-inputs"><nav aria-label="内容来源">{[['url', '视频链接'], ['text', '已有稿件'], ['creation', '已保存稿件']].map(([id, label]) => <button type="button" key={id} aria-pressed={sourceMode === id} onClick={() => setSourceMode(id as typeof sourceMode)}>{label}</button>)}</nav>
      {sourceMode === 'url' ? <><label>粘贴视频链接，每行一条<textarea rows={4} value={value.links} onChange={e => draft.update(before => ({ ...before, links: e.target.value }))} placeholder="支持视频链接或分享内容" /></label><button type="button" className="secondary" onClick={addLinks}>添加到本批</button></> : sourceMode === 'text' ? <><label>稿件标题<input value={value.title} maxLength={300} onChange={e => draft.update(before => ({ ...before, title: e.target.value }))} /></label><label>完整稿件<textarea rows={5} maxLength={30000} value={value.body} onChange={e => draft.update(before => ({ ...before, body: e.target.value }))} /></label><button type="button" className="secondary" onClick={addText}>添加这份稿件</button></> : <>{scriptError && <p role="status">{scriptError}</p>}<label>选择已确认稿件<select defaultValue="" onChange={e => { const selected = scripts.find(i => i.id === e.target.value); if (selected && !value.rows.some(r => r.source.kind === 'creation' && r.source.creation_id === selected.id)) draft.update(before => ({ ...before, rows: [...before.rows, newRow({ kind: 'creation', creation_id: selected.id, expected_version: selected.version }, selected.title)] })); e.target.value = ''; }}><option value="">请选择稿件</option>{scripts.map(item => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label></>}
      <div className="wb-content-list"><h3>已添加 {value.rows.length} 条内容</h3>{value.rows.map((row, index) => <article key={row.id}><span>{String(index + 1).padStart(2, '0')}</span><div><input aria-label={`第${index + 1}条任务名称`} value={row.title} maxLength={300} disabled={row.state === 'accepted'} onChange={e => updateRow(row.id, { title: e.target.value })} /><small>{row.source.kind === 'url' ? row.source.url : row.source.kind === 'text' ? '已有稿件' : '已保存稿件'}{row.state === 'accepted' ? ' · 已安排' : row.state === 'preparing' ? ' · 正在检查' : row.state === 'ready' ? ' · 已准备好' : ''}</small>{row.businessNumber && <TaskNumber label="任务编号" value={row.businessNumber} />}{row.error && <p className="wb-error">{row.error}</p>}</div><select aria-label={`第${index + 1}条画幅`} value={row.aspect || ''} disabled={row.state === 'accepted'} onChange={e => updateRow(row.id, { aspect: e.target.value as VideoAspect || undefined, settingsRevision:(row.settingsRevision || 0)+1, override:undefined })}><option value="">跟随本批画幅</option><option value="portrait">竖屏</option><option value="landscape">横屏</option></select><button type="button" className="text-button" disabled={locked || row.state==='accepted'} onClick={()=>setEditingRow(row.id)}>{row.override?'修改本条设置':'设置本条形象和模板'}</button><button type="button" className="text-button" disabled={row.state === 'accepted'} onClick={() => draft.update(before => ({ ...before, rows: before.rows.filter(r => r.id !== row.id) }))}>移除</button></article>)}</div></fieldset>
      <footer className="wb-footer"><span>每条内容默认跟随本批设置，也可单独选择形象和模板。</span><button type="button" className="primary" disabled={locked || !value.rows.some(r => r.state !== 'accepted')} onClick={() => setStep(2)}>下一步，设置制作 →</button></footer></>
      : <><button type="button" className="text-button" disabled={locked} onClick={() => setStep(1)}>← 修改本批内容（{value.rows.length}条）</button><Setup {...props} draftKind={props.configurationDraftKind || `${draftKind}:configuration`} configurationOnly batchHasUrls={value.rows.some(row=>row.state!=="accepted"&&row.source.kind==="url")} onConfigure={arrange} configurationExtras={<section className="wb-schedule"><div><label>本批名称（选填）<input maxLength={100} value={value.name} disabled={locked || Boolean(value.rootBatchId)} onChange={e => draft.update(before => ({ ...before, name: e.target.value }))} placeholder="例如：今晚的口播" /></label></div><h3>什么时候开始</h3><div className="wb-start-options"><button type="button" className="secondary" aria-pressed={value.when === 'now'} disabled={locked} onClick={() => draft.update(before => ({ ...before, when: 'now' }))}>立即开始</button><button type="button" className="secondary" aria-pressed={value.when === 'scheduled'} disabled={locked} onClick={() => draft.update(before => ({ ...before, when: 'scheduled' }))}>定时开始</button></div>{value.when === 'scheduled' && <div className="wb-time-fields"><label>计划开始时间<input type="datetime-local" aria-label="计划开始时间" value={value.at} disabled={locked} onChange={e => draft.update(before => ({ ...before, at: e.target.value }))} /><small>跟随这台电脑的时区</small></label><label>错过时间时<select value={value.missed} disabled={locked} onChange={e => draft.update(before => ({ ...before, missed: e.target.value as Value['missed'] }))}><option value="ask">恢复后询问我</option><option value="catch_up">24小时内恢复后补执行</option></select></label></div>}<p>定时开始需要这台电脑开机、工作台在后台运行。</p></section>} /></>}
  </section>;
}
