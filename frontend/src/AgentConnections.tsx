import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import WorkBuddySetup from "./WorkBuddySetup";
import ConnectorDefaults from "./ConnectorDefaults";

type State = { auto_configure: boolean; clients: { client: "workbuddy" | "codex"; name: string; status: string; message: string; skills_need_attention?: boolean }[] };
const labels: Record<string, string> = { not_detected: "未检测到", missing: "待配置", configured: "配置已就绪", verified: "已验证", conflict: "需要处理" };
export function AgentConnectionStartup({ enabled }: { enabled: boolean }) {
  const started = useRef(false);
  useEffect(() => {
    if (!enabled || started.current) return;
    started.current = true;
    void api("/agent-connections/auto", { method: "POST", body: "{}" }).catch(() => { /* Settings provides status and retry. */ });
  }, [enabled]);
  return null;
}
export default function AgentConnections({ userId, active, onAuthError }: { userId: string; active: boolean; onAuthError: (error: unknown) => void }) {
  const [state, setState] = useState<State | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [details, setDetails] = useState(false);
  const generation = useRef(0);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  async function act(client?: string) {
    const request = ++generation.current;
    setBusy(true); setError("");
    try {
      const value = await api<State>(client ? "/agent-connections/configure" : "/agent-connections", client ? { method: "POST", body: JSON.stringify({ client }) } : undefined);
      if (alive.current && request === generation.current) setState(value);
    } catch (reason) {
      if (!alive.current || request !== generation.current) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      setError("暂时无法完成连接配置，请刷新状态后重试。已有配置会保留。");
    } finally { if (alive.current && request === generation.current) setBusy(false); }
  }
  useEffect(() => { if (active) void act(); else generation.current++; }, [active]);
  async function preference(enabled: boolean) {
    const previous = state?.auto_configure ?? true;
    setState(value => value && { ...value, auto_configure: enabled });
    setBusy(true); setError("");
    try { await api("/agent-connections/preferences", { method: "PUT", body: JSON.stringify({ auto_configure: enabled }) }); if (alive.current) setState(value => value && { ...value, auto_configure: enabled }); }
    catch (reason) { if (alive.current) { setState(value => value && { ...value, auto_configure: previous }); setError("设置未保存，请重试。"); if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); } }
    finally { if (alive.current) setBusy(false); }
  }
  return <div className="agent-connections">
    <div className="agent-connection-intro"><p>让已安装的 AI 工具使用工作台资料和创作能力。</p><button className="secondary" type="button" disabled={busy} onClick={() => void act()}>{busy ? "正在检查…" : "刷新状态"}</button></div>
    {error && <p role="alert" className="alert error">{error}</p>}
    {!state && !error && <p role="status">正在检测本机 AI 工具…</p>}
    {state?.clients.map(client => <article className="agent-connection-card" key={client.client}><div><h2>{client.name}<span>{labels[client.status] || "需要检查"}</span></h2><p>{client.message}</p>{client.skills_need_attention && <p>部分配套技能需要检查，可展开连接详情处理。</p>}</div><div className="agent-connection-actions">{["missing", "configured", "verified"].includes(client.status) && <button type="button" className="secondary" disabled={busy} onClick={() => void act(client.client)}>{client.status === "missing" ? "配置连接" : "检查并配置"}</button>}{client.client === "workbuddy" && <button type="button" className="text-button" onClick={() => setDetails(value => !value)}>{details ? "收起详情" : "连接详情"}</button>}</div></article>)}
    {state && <label className="agent-auto-setting"><input type="checkbox" checked={state.auto_configure} disabled={busy} onChange={event => void preference(event.target.checked)} /><span>启动时自动配置已安装的 AI 工具<small>保留已有设置；外部工具要求的启用与授权仍由你完成。</small></span></label>}
    {details && <WorkBuddySetup active={active} onAuthError={onAuthError} />}
    <ConnectorDefaults userId={userId} active={active} onAuthError={onAuthError} />
  </div>;
}
