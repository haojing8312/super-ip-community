import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import "./media-continuity.css";

export type MediaHandoffStatus = "prepared" | "accepted" | "running" | "needs_input" | "failed" | "succeeded";
export type MediaHandoffSnapshot = {
  shots?: { avatar_id: string; avatar?: { id: string; version: number; name: string; kind: string } }[];
  title: string;
  instruction: string;
  script: string;
  avatar_id?: string | null;
  voice_id?: string | null;
  creation_id?: string | null;
  revision?: number | null;
  parent_job_id?: string | null;
  avatar?: { id: string; version: number; name: string; kind: string } | null;
  voice?: { id: string; version: number; name: string; kind: string } | null;
  creation?: { id: string; revision: number; title?: string; script: string } | null;
  parent_job?: { id: string; title?: string; script?: string; status?: string } | null;
};
export type MediaHandoff = {
  id: string;
  request_id: string;
  version: number;
  status: MediaHandoffStatus;
  stage: string;
  snapshot: MediaHandoffSnapshot;
  result_job_id: string | null;
  error: string | null;
  created_at: string;
  updated_at: string;
};
export type MediaHandoffPrepareInput = {
  shots?: { avatar_id: string; expected_version?: number }[];
  request_id: string;
  title: string;
  instruction: string;
  script?: string;
  avatar_id?: string;
  voice_id?: string;
  creation_id?: string;
  revision?: number;
  parent_job_id?: string;
};

export async function createHandoff(input: MediaHandoffPrepareInput) {
  const result = await api<{ handoff: MediaHandoff }>("/media/handoffs", {
    method: "POST", body: JSON.stringify({ script: "", ...input }),
  });
  return result.handoff;
}

const statusNames: Record<MediaHandoffStatus, string> = {
  prepared: "待发送", accepted: "WorkBuddy 已接收", running: "正在制作", needs_input: "需要补充资料",
  failed: "制作失败", succeeded: "成片已归档",
};

export interface MediaHandoffsProps {
  initialId?: string;
  active: boolean;
  onAuthError: (error: unknown) => void;
  refreshKey?: string | number;
  embedded?: boolean;
  onPrepare?: () => void;
  onOpenResult?: (jobId: string) => void;
  onRetry?: (snapshot: MediaHandoffSnapshot) => void;
}

export default function MediaHandoffs({ active, onAuthError, refreshKey, initialId, embedded = false, onPrepare, onOpenResult, onRetry }: MediaHandoffsProps) {
  const [items, setItems] = useState<MediaHandoff[]>([]);
  const [selected, setSelected] = useState("");
  useEffect(() => { if (initialId) setSelected(initialId); }, [initialId]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const alive = useRef(false);
  const requestInFlight = useRef(false);
  const instructionRef = useRef<HTMLTextAreaElement>(null);
  const load = useCallback(async (silent = false) => {
    if (silent && document.hidden) return;
    if (requestInFlight.current) return;
    requestInFlight.current = true;
    if (!silent) setLoading(true);
    try {
      const result = await api<{ items: MediaHandoff[] }>("/media/handoffs");
      if (initialId && !result.items.some(item => item.id === initialId)) {
        const detail = await api<{ handoff: MediaHandoff }>(`/media/handoffs/${encodeURIComponent(initialId)}`);
        result.items = [detail.handoff, ...result.items];
      }
      if (!alive.current) return;
      setError("");
      setItems(result.items);
      setSelected(current => result.items.some(item => item.id === current) ? current : result.items[0]?.id || "");
    } catch (failure) {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
      else setError(failure instanceof Error ? failure : "交接单读取失败。");
    } finally {
      requestInFlight.current = false;
      if (alive.current && !silent) setLoading(false);
    }
  }, [onAuthError, initialId]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh(silent: boolean) {
      await load(silent);
      if (!cancelled) timer = setTimeout(() => void refresh(true), 5000);
    }
    void refresh(false);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, refreshKey, load]);
  const current = items.find(item => item.id === selected) ?? null;
  const Title = embedded ? "h2" : "h1";
  const copyText = current ? `${current.snapshot.instruction}\n\n交接单 ID：${current.id}\n请先调用 media_handoff_get 读取固定输入，再用 media_handoff_update 回写接收和真实阶段。完成真实 MP4 后调用 media_result_import，并传 handoff_id=${current.id}。` : "";
  async function copy() {
    if (!current) return;
    try {
      await navigator.clipboard.writeText(copyText);
      setNotice("指令已复制，请发送到 WorkBuddy。收到任务后，这里会更新进度。");
    } catch {
      const details = instructionRef.current?.closest("details");
      if (details) details.open = true;
      instructionRef.current?.focus(); instructionRef.current?.select();
      setNotice.failure("未能自动复制，请在指令框按 Ctrl+C。交接状态没有改变。");
    }
  }
  return <section className={`media-continuity${embedded ? " is-embedded" : ""}`} aria-labelledby="media-handoffs-title">
    <div className="page-heading"><div>{!embedded && <p className="eyebrow">查看视频制作进度</p>}<Title id="media-handoffs-title">WorkBuddy 任务</Title><p className="muted">查看 WorkBuddy 是否已接收任务、正在制作或需要补充资料，完成后可打开成片。</p></div><div className="continuity-heading-actions">{onPrepare && <button className="primary" onClick={onPrepare}>准备新任务</button>}<button className="secondary" disabled={loading} onClick={() => void load()}>{loading ? "正在读取…" : "刷新"}</button></div></div>
    {error && <div className="alert error continuity-load-error" role="alert"><span>{error}</span><button className="secondary" disabled={loading} onClick={() => void load()}>重新读取任务</button></div>}{notice && <p className="alert notice" role="status">{notice}</p>}
    {!items.length && loading ? <p className="continuity-loading" role="status">正在读取 WorkBuddy 任务…</p> : !items.length && error ? null : !items.length ? <div className="panel continuity-empty"><h2>还没有 WorkBuddy 制作任务</h2><p className="muted">将口播稿和素材的制作指令发给 WorkBuddy。</p>{onPrepare && <button className="primary" onClick={onPrepare}>准备第一个任务</button>}</div> : <div className="continuity-layout">
      <aside className="panel continuity-list" aria-label="视频制作任务列表">{items.map(item => <button key={item.id} className={item.id === current?.id ? "is-selected" : ""} aria-pressed={item.id === current?.id} onClick={() => { setSelected(item.id); setNotice(""); }}><strong>{item.snapshot.title}</strong><span>{statusNames[item.status]}</span><small>{new Date(item.updated_at).toLocaleString("zh-CN", { hour12: false })}</small></button>)}</aside>
      {current && <article className="panel continuity-detail"><div className="continuity-detail-heading"><div><p className={`continuity-status is-${current.status}`}>{statusNames[current.status]}</p><h2>{current.snapshot.title}</h2></div><small>更新于 {new Date(current.updated_at).toLocaleString("zh-CN", { hour12: false })}</small></div><p role="status">{current.stage}</p>{current.error && <p className="alert error">{current.error}</p>}
        <dl><div><dt>形象</dt><dd>{current.snapshot.avatar?.name || "交接时未指定"}</dd></div><div><dt>声音</dt><dd>{current.snapshot.voice?.name || "交接时未指定"}</dd></div><div><dt>稿件来源</dt><dd>{current.snapshot.creation ? `${current.snapshot.creation.title || "确认稿"} · 版本 ${current.snapshot.creation.revision}` : "独立口播稿"}</dd></div><div><dt>原作品</dt><dd>{current.snapshot.parent_job?.title || (current.snapshot.parent_job_id ? "已关联" : "无")}</dd></div></dl>
        {current.snapshot.script && <details><summary>查看本次口播稿</summary><p className="continuity-script">{current.snapshot.script}</p></details>}
        {current.status === "failed" && onRetry && <div className="continuity-actions"><button className="primary" onClick={() => onRetry(current.snapshot)}>用相同输入准备新任务</button><span className="muted">原任务记录会保留，重试会创建新任务。</span></div>}
        <details><summary>查看发送给 WorkBuddy 的内容</summary><label htmlFor="media-handoff-instruction" className="visually-hidden">交给 WorkBuddy 的指令</label><textarea id="media-handoff-instruction" ref={instructionRef} readOnly rows={6} value={copyText}/></details>
        <div className="continuity-actions"><button className="secondary" onClick={() => void copy()}>复制交接指令</button>{current.result_job_id && onOpenResult && <button className="primary" onClick={() => onOpenResult(current.result_job_id!)}>查看成片</button>}</div>
        <p className="muted continuity-boundary">复制后请发送给 WorkBuddy，收到任务后的状态会自动更新。需要重做时，请准备新任务。</p>
      </article>}
    </div>}
  </section>;
}
