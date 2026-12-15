import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import type { TaskTarget } from "./task-records";
import { taskHistory, formatTaskTime, type HistoryTask, type HistoryTarget } from "./task-history-api";
import TaskHistoryDetail from "./TaskHistoryDetail";
import TaskStatistics from "./TaskStatistics";
import { workflowStatus } from "./workflow-execution-api";
import "./task-center.css";

export default function TaskCenter({ request = 0, onNavigate, onAuthError }: { request?: number; onNavigate: (target: TaskTarget) => void; onAuthError?: (error: unknown) => void }) {
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [records, setRecords] = useState<HistoryTask[]>([]);
  const [error, setError] = useScopedError();
  const [count, setCount] = useState(0);
  const [attentionCount, setAttentionCount] = useState(0);
  const [selected, setSelected] = useState<HistoryTarget | null>(null);
  const [cursor, setCursor] = useState<string | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [filter, setFilter] = useState("all");
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState(""), [model, setModel] = useState(""), [fromDate, setFromDate] = useState(""), [toDate, setToDate] = useState("");
  const [statistics, setStatistics] = useState(false);
  const dateBound = (date: string, next = false) => { if (!date) return ""; const value = new Date(date + "T00:00:00"); if (next) value.setDate(value.getDate() + 1); return Number.isFinite(value.getTime()) ? value.toISOString() : ""; };
  const filters = { kind, model, since: dateBound(fromDate), until: dateBound(toDate, true) };
  const [refresh, setRefresh] = useState(0);
  const dialog = useRef<HTMLDialogElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const opener = useRef<HTMLButtonElement | null>(null);
  const auth = useRef(onAuthError); auth.current = onAuthError;
  useEffect(() => {
    const openFromProgress = () => {
      opener.current = document.activeElement instanceof HTMLButtonElement ? document.activeElement : null;
      setSelected(null); setStatistics(false); setFilter('all'); setQuery(''); setKind(''); setModel(''); setFromDate(''); setToDate('');
      setCursor(null); setNextCursor(null); setRecords([]); setLoading(true); setRefresh(value=>value+1); setOpen(true);
    };
    window.addEventListener('superip-open-task-center',openFromProgress);
    return () => window.removeEventListener('superip-open-task-center',openFromProgress);
  }, []);
  useEffect(() => { if (request) setOpen(true); }, [request]);
  useEffect(() => {
    if (!open) return;
    dialog.current?.showModal();
    return () => { dialog.current?.close(); (opener.current?.isConnected ? opener.current : trigger.current)?.focus(); };
  }, [open]);
  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    const controller = new AbortController();
    async function read() {
      if (fromDate && toDate && fromDate > toDate) { setError("结束日期不能早于开始日期。"); setLoading(false); return; }
      if (document.hidden) { timer = setTimeout(read, 30000); return; }
      setLoading(true);
      try {
        const value = await taskHistory.list(query, filter, cursor, AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]), { kind, model, since: dateBound(fromDate), until: dateBound(toDate, true) });
        if (stopped) return;
        setRecords(previous => cursor ? [...new Map([...previous, ...value.items].map(item => [item.key, item])).values()] : value.items);
        setCount(value.running_count); setAttentionCount(value.attention_count ?? 0); setNextCursor(value.next_cursor); setError("");
      } catch (reason) {
        if (stopped) return;
        setError("任务记录暂时无法更新，请重试。");
        if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current?.(reason);
      } finally { if (!stopped) setLoading(false); }
      // Keep older pages stable while reading; explicit refresh starts at the top.
      if (!cursor) timer = setTimeout(read, open ? 10000 : 60000);
    }
    timer = setTimeout(() => void read(), query ? 250 : 0);
    return () => { stopped = true; controller.abort(); clearTimeout(timer); };
  }, [open, refresh, query, filter, cursor, kind, model, fromDate, toDate]);
  const close = () => { setOpen(false); setExpanded(false); setSelected(null); setStatistics(false); };
  const resetList = () => { setCursor(null); setNextCursor(null); setRecords([]); setLoading(true); };
  return <>
    <button ref={trigger} type="button" className="chrome-action" aria-haspopup="dialog" aria-expanded={open} onClick={event => { opener.current = event.currentTarget; setOpen(true); }}>任务{count > 0 && <span className="task-count">{count}</span>}</button>
    {attentionCount > 0 && <button type="button" className="chrome-action task-attention-trigger" aria-haspopup="dialog" aria-expanded={open && filter === "attention"} onClick={event => { opener.current = event.currentTarget; resetList(); setSelected(null); setStatistics(false); setFilter("attention"); setOpen(true); }}>待处理 {attentionCount}</button>}
    {open && <dialog ref={dialog} className={`task-drawer${expanded || selected || statistics ? " task-drawer-expanded" : ""}`} aria-labelledby="task-center-title" onKeyDown={event => { if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); } }} onCancel={event => { event.preventDefault(); close(); }} onClick={event => { if (event.target === event.currentTarget) { const r = event.currentTarget.getBoundingClientRect(); if (event.clientX < r.left || event.clientX > r.right || event.clientY < r.top || event.clientY > r.bottom) close(); } }}>
      <header><div><h2 id="task-center-title">任务</h2></div><button type="button" className="text-button" onClick={close} aria-label="关闭任务">关闭</button></header>
      {statistics ? <><button className="text-button task-back" type="button" onClick={() => setStatistics(false)}>← 返回任务列表</button><div className="task-records"><TaskStatistics query={query} filters={filters} onAuthError={onAuthError} /></div></> : selected ? <><button className="text-button task-back" type="button" onClick={() => setSelected(null)}>← 返回任务列表</button><div className="task-records"><TaskHistoryDetail key={`${selected.source}:${selected.id}`} target={selected} onNavigate={target => { close(); onNavigate(target); }} onAuthError={onAuthError} /></div></> : <>
        <div className="task-toolbar"><label><span className="visually-hidden">搜索任务</span><input type="search" value={query} onChange={event => { resetList(); setQuery(event.target.value); }} placeholder="搜索名称或任务编号" /></label><button type="button" className="secondary" disabled={loading} onClick={() => { setCursor(null); setRefresh(value => value + 1); }}>{loading ? "更新中…" : "刷新"}</button></div>
        <details className="task-query-filters"><summary>类型、模型与日期筛选</summary><div className="task-filter-grid">
          <label>任务类型<select aria-label="任务类型" value={kind} onChange={event => { resetList(); setKind(event.target.value); }}>{[["", "全部类型"], ["writing", "口播稿"], ["narration", "配音"], ["avatar", "数字人"], ["edit", "剪辑"], ["captions", "字幕"], ["cover", "封面"], ["metadata", "标题文案"], ["learning", "对标与选题"], ["transcription", "参考文案提取"], ["other", "其他任务"]].map(([value, label]) => <option value={value} key={value}>{label}</option>)}</select></label>
          <label>模型<input aria-label="模型筛选" value={model} placeholder="模型名称或编号" onChange={event => { resetList(); setModel(event.target.value); }} /></label>
          <label>开始日期<input aria-label="开始日期" type="date" value={fromDate} onChange={event => { resetList(); setFromDate(event.target.value); }} /></label>
          <label>结束日期<input aria-label="结束日期" type="date" value={toDate} onChange={event => { resetList(); setToDate(event.target.value); }} /></label>
          <button type="button" className="text-button" onClick={() => { resetList(); setKind(""); setModel(""); setFromDate(""); setToDate(""); setRefresh(value => value + 1); }}>清除筛选</button>
        </div></details>
        <nav className="task-filters" aria-label="任务状态">{[["all", "全部"], ["running", "进行中"], ["attention", "需要处理"], ["ended", "已结束"]].map(([id, name]) => <button type="button" key={id} aria-pressed={filter === id} onClick={() => { if (filter !== id) { resetList(); setFilter(id); } }}>{name}</button>)}</nav>
        {error && <p className="task-warning" role="status">{error}<button className="text-button" type="button" onClick={() => setRefresh(value => value + 1)}>重试</button></p>}
        <div className="task-records" aria-busy={loading}>{records.map(row => <button type="button" className="task-record" data-task-key={row.key} key={row.key} onClick={() => setSelected(row.target)}><span className="task-record-heading"><strong>{row.title}</strong><span className={`task-status ${row.state}`}>{row.status}</span></span><span className="task-record-meta">{row.kind}{row.is_workflow ? ` · ${row.attempt_count} 次执行` : ""}</span>{row.execution && <span className="we-list-status">{row.execution.stages.find(stage => stage.id === row.execution?.current_stage)?.label} · {workflowStatus(row.execution.status)}{row.execution.blocking_reason ? ` · ${row.execution.blocking_reason.message}` : ""}</span>}<span className="task-record-number" title={row.task_number}>编号：{row.task_number}</span><span className="task-record-meta">创建：{formatTaskTime(row.created_at)}<span>查看详情 →</span></span></button>)}{!records.length && <p className="task-empty">{loading ? "正在读取任务…" : error ? "暂时无法读取记录。" : query ? "没有找到匹配的内容，试试其他名称。" : "暂无记录。"}</p>}{nextCursor && <button type="button" className="secondary" disabled={loading} onClick={() => setCursor(nextCursor)}>{loading ? "正在读取…" : "加载更早任务"}</button>}</div>
        <footer><small>显示本机已保存的记录；云端最新结果请打开对应功能查看。</small><button type="button" className="text-button" disabled={Boolean(fromDate && toDate && fromDate > toDate)} onClick={() => setStatistics(true)}>统计与导出</button><button type="button" className="text-button" onClick={() => setExpanded(value => !value)}>{expanded ? "收起列表" : "展开列表"}</button></footer>
      </>}
    </dialog>}
  </>;
}
