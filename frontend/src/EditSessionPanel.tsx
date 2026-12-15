import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import "./EditSessionPanel.css";

type TimelineRow = { t: number; level: "info" | "ai" | "retry" | "error"; message: string };
type Item =
  | { type: "system"; text: string }
  | { type: "text"; text: string }
  | { type: "thinking"; text: string }
  | { type: "tool_call"; id: string; tool: string; label: string; input: string }
  | { type: "tool_result"; id: string; tool: string; error: boolean; output: string }
  | { type: "result"; error: boolean; text: string; usage?: Record<string, number>; turns?: number };
type Session = { attempt: number; model: string; resumed: boolean; finished: boolean; started_at: number; finished_at?: number;
  usage?: Record<string, number>; stuck?: unknown; items?: Item[] };
type View = { available: boolean; status?: "running" | "completed" | "failed"; failure?: string;
  usage?: Record<string, number>; timeline?: TimelineRow[]; sessions?: Session[] };

const clock = (t: number) => new Date(t * 1000).toLocaleTimeString("zh-CN", { hour12: false });
const number = (value?: number) => (value || 0).toLocaleString("zh-CN");

/** "制作过程": plain progress for everyone, the complete AI conversation under 查看详情. */
export default function EditSessionPanel({ base, onClose }: { base: string; onClose: () => void }) {
  const [view, setView] = useState<View | null>(null);
  const [detail, setDetail] = useState(false);
  const [error, setError] = useState("");
  const close = useRef<HTMLButtonElement>(null);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => { close.current?.focus(); }, []);
  useEffect(() => {
    let alive = true;
    let timer: number | undefined;
    const load = async () => {
      try {
        const next = await api<View>(`${base}/session${detail ? "?detail=true" : ""}`);
        if (!alive) return;
        setView(next); setError("");
        if (next.available && next.status === "running") timer = window.setTimeout(load, detail ? 5000 : 3000);
      } catch (failure) {
        if (alive) setError(failure instanceof Error ? failure.message : "暂时无法读取制作过程，请稍后重试。");
      }
    };
    void load();
    return () => { alive = false; if (timer) window.clearTimeout(timer); };
  }, [base, detail]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  useEffect(() => { if (view?.status === "running") end.current?.scrollIntoView({ block: "end" }); }, [view]);

  const status = view?.status === "completed" ? "已完成" : view?.status === "failed" ? "已停止" : "进行中";
  return <>
    <button type="button" className="esp-backdrop" aria-label="关闭制作过程" onClick={onClose} />
    <aside className="esp-panel" role="dialog" aria-modal="true" aria-label="AI 剪辑制作过程">
      <header className="esp-head">
        <div>
          <h2>制作过程</h2>
          {view?.available && <span className={`esp-status esp-status-${view.status}`}>{status}</span>}
        </div>
        <button ref={close} type="button" className="esp-close" onClick={onClose} aria-label="关闭">×</button>
      </header>
      <div className="esp-body">
        {error && <p role="alert" className="esp-error">{error}</p>}
        {!view && !error && <p className="esp-muted">正在读取…</p>}
        {view && !view.available && <p className="esp-muted">这个任务没有可查看的 AI 剪辑过程（旧任务或尚未开始）。</p>}
        {view?.available && <>
          {view.failure && <p role="alert" className="esp-failure">{view.failure}</p>}
          <ol className="esp-timeline">
            {(view.timeline || []).map((row, index) => <li key={index} className={`esp-row esp-${row.level}`}>
              <time>{clock(row.t)}</time><span>{row.message}</span>
            </li>)}
          </ol>
          <div className="esp-detail-toggle">
            <button type="button" className="pd-text-button" aria-expanded={detail} onClick={() => setDetail(!detail)}>
              {detail ? "收起完整会话" : "查看详情：完整 AI 会话"}
            </button>
            {view.usage && <span className="esp-muted">累计用量：输入 {number(view.usage.input_tokens)} · 缓存读取 {number(view.usage.cache_read_input_tokens)} · 输出 {number(view.usage.output_tokens)} tokens</span>}
          </div>
          {detail && (view.sessions || []).map(session => <section key={session.attempt} className="esp-session">
            <h3>第 {session.attempt} 次会话{session.resumed ? "（继续剪辑）" : ""} · {session.model} · {clock(session.started_at)}</h3>
            {(session.items || []).map((item, index) => <SessionItem key={index} item={item} />)}
          </section>)}
          <div ref={end} />
        </>}
      </div>
    </aside>
  </>;
}

function SessionItem({ item }: { item: Item }) {
  if (item.type === "text") return <div className="esp-msg esp-msg-text">{item.text}</div>;
  if (item.type === "thinking") return <details className="esp-msg esp-msg-thinking"><summary>思考</summary><pre>{item.text}</pre></details>;
  if (item.type === "system") return <div className="esp-msg esp-msg-system">{item.text}</div>;
  if (item.type === "tool_call") return <details className="esp-msg esp-msg-call"><summary>{item.label}<code>{item.tool}</code></summary><pre>{item.input}</pre></details>;
  if (item.type === "tool_result") return <details className={`esp-msg esp-msg-output${item.error ? " esp-msg-failed" : ""}`}>
    <summary>{item.error ? "执行失败" : "执行结果"}<code>{item.tool}</code></summary><pre>{item.output}</pre></details>;
  return <div className={`esp-msg esp-msg-result${item.error ? " esp-msg-failed" : ""}`}>
    会话结束{item.turns ? ` · ${item.turns} 轮` : ""}{item.text ? `：${item.text}` : ""}
  </div>;
}
