import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { api, ApiError } from "./api";
import AsrSetupProgress, { AsrSetupFailureDetails, asrSetupSize, asrSetupMessage, type AsrSetupJob } from "./AsrSetupProgress";
import "./component-center.css";
import WorkflowReadiness, { type WorkflowReadinessReport } from "./WorkflowReadiness";

export type ComponentItem = {
  id: string;
  title: string;
  description: string;
  status: "ready" | "not_ready" | "running" | "running_other" | "unavailable" | "error" | "manual" | "optional";
  version?: string;
  path?: string;
  download_bytes?: number;
  required_free_bytes?: number;
  message?: string;
  action: "prepare" | "configure" | "open_agent" | "open_workbuddy" | "none";
  capability?: "asr" | "alignment";
  job?: AsrSetupJob | null;
};
export type ComponentCenterState = { workdir_ready: boolean; workdir_message?: string; data_dir: string; items: ComponentItem[]; workflow?: WorkflowReadinessReport };
export type ComponentCenterProps = {
  active: boolean;
  onAuthError: (error: unknown) => void;
  onWorkDirectory: () => void;
  onMediaSettings: () => void;
  onLocalAgent: () => void;
  onWorkBuddy: () => void;
  onIntegrations: () => void;
  preparationBlocked?: boolean;
};
const statusNames: Record<ComponentItem["status"], string> = {
  ready: "基础检查通过", not_ready: "待准备", running: "正在准备", running_other: "准备中", unavailable: "暂不可下载", error: "需要修复", manual: "需离线准备", optional: "云端无需安装",
};
const running = (item: ComponentItem) => item.status === "running" || item.status === "running_other";
const runtimeComponent = (item: ComponentItem) => ["customer-service", "video-render", "native-edit"].includes(item.id);

/** Lists real capability checks; loading this page never installs anything. */
export default function ComponentCenter({ active, onAuthError, onWorkDirectory, onMediaSettings, onLocalAgent, onWorkBuddy, onIntegrations, preparationBlocked = false }: ComponentCenterProps) {
  const heading = useId();
  const [state, setState] = useState<ComponentCenterState | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const alive = useRef(true);
  const activeRef = useRef(active);
  const authStopped = useRef(false);
  const lock = useRef(false);
  const request = useRef(0);
  const epoch = useRef(0);
  const authCallback = useRef(onAuthError);
  activeRef.current = active;
  authCallback.current = onAuthError;
  useEffect(() => { alive.current = true; return () => { alive.current = false; epoch.current++; request.current++; }; }, []);
  const canUpdate = useCallback((generation: number) => alive.current && activeRef.current && generation === epoch.current && !authStopped.current, []);
  const fail = useCallback((reason: unknown, generation: number) => {
    if (!canUpdate(generation)) return;
    if (reason instanceof ApiError && isAuthenticationError(reason)) {
      authStopped.current = true;
      request.current++;
      setError(reason);
      authCallback.current(reason);
    } else setError(reason instanceof Error ? reason : "组件状态读取失败，请重试。");
  }, [canUpdate]);
  const refresh = useCallback(async (check = false) => {
    const generation = epoch.current;
    if (!canUpdate(generation)) return;
    const sequence = ++request.current;
    try {
      const result = await api<ComponentCenterState>(check ? "/components/check" : "/components/status", {
        ...(check ? { method: "POST" } : {}), signal: AbortSignal.timeout(120000),
      });
      if (!canUpdate(generation) || sequence !== request.current) return;
      setState(result);
      setError("");
      return result;
    } catch (reason) { if (sequence === request.current) fail(reason, generation); }
  }, [canUpdate, fail]);

  useEffect(() => {
    epoch.current++;
    request.current++;
    if (!active || authStopped.current) return;
    void refresh();
    const recheck = () => { if (!lock.current) void refresh(); };
    window.addEventListener("speech-setup-changed", recheck);
    window.addEventListener("media-config-changed", recheck);
    window.addEventListener("work-directory-changed", recheck);
    window.addEventListener("runtime-components-changed", recheck);
    return () => {
      epoch.current++; request.current++;
      window.removeEventListener("speech-setup-changed", recheck);
      window.removeEventListener("media-config-changed", recheck);
      window.removeEventListener("work-directory-changed", recheck);
      window.removeEventListener("runtime-components-changed", recheck);
    };
  }, [active, refresh]);
  const hasRunning = state?.items.some(running) || false;
  useEffect(() => {
    if (!active || !hasRunning || authStopped.current) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const poll = async () => {
      if (!lock.current) await refresh();
      if (!cancelled && !authStopped.current) timer = setTimeout(() => void poll(), 2000);
    };
    timer = setTimeout(() => void poll(), 2000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, hasRunning, refresh]);

  async function act(item: ComponentItem, cancel = false) {
    const generation = epoch.current;
    if (lock.current || !canUpdate(generation) || !runtimeComponent(item)) return;
    if (cancel ? item.status !== "running" || !item.job : preparationBlocked || !state?.workdir_ready || item.action !== "prepare" || state.items.some(running) || item.status === "ready" || item.status === "unavailable") return;
    lock.current = true; request.current++;
    setBusy(item.id); setError(""); setNotice("");
    try {
      const path = cancel ? `/components/${encodeURIComponent(item.id)}/cancel` : `/components/${encodeURIComponent(item.id)}/prepare`;
      await api(path, {
        method: "POST", signal: AbortSignal.timeout(cancel ? 20000 : 120000),
      });
      if (!canUpdate(generation)) return;
      setNotice(cancel ? "已请求取消准备。" : "组件准备已开始，切换页面后会继续。" );
      window.dispatchEvent(new Event("runtime-components-changed"));
      await refresh();
    } catch (reason) {
      fail(reason, generation);
      // The service may have accepted a request whose response was lost.
      // Reconcile before enabling another preparation action.
      if (canUpdate(generation)) { await refresh(); fail(reason, generation); }
    } finally {
      lock.current = false;
      if (alive.current) setBusy("");
    }
  }
  async function check() {
    const generation = epoch.current;
    if (lock.current || !canUpdate(generation)) return;
    lock.current = true; setBusy("check"); setNotice("");
    try { if (await refresh(true)) setNotice("已重新检查本机组件。缺失项可按使用需要准备。"); }
    finally { lock.current = false; if (alive.current) setBusy(""); }
  }
  function open(item: ComponentItem) {
    if (!canUpdate(epoch.current) || lock.current) return;
    if (item.action === "configure") onMediaSettings();
    else if (item.action === "open_agent") onLocalAgent();
    else if (item.action === "open_workbuddy") onWorkBuddy();
  }
  if (!active) return null;
  const readyCount = state?.items.filter(item => item.status === "ready").length || 0;
  const optionalCount = state?.items.filter(item => item.status === "optional").length || 0;
  const disabled = Boolean(busy) || authStopped.current;
  return <section className="component-center" aria-labelledby={heading}>
    <header className="cc-heading"><div><h1 id={heading}>组件与依赖</h1><p>统一检查这台电脑的创作工具，按需要准备，自动保存在工作目录。</p></div><button type="button" className="secondary" disabled={disabled} onClick={() => void check()}>{busy === "check" ? "正在检查…" : "重新检查"}</button></header>
    <section className={`cc-workdir ${state?.workdir_ready === false ? "needs-attention" : ""}`} aria-label="组件保存位置">
      <div><strong>工作目录</strong><p className="cc-directory">{state?.data_dir || "正在读取保存位置…"}</p><small>{state?.workdir_message || "下载的组件、模型和下载缓存统一保存在这里。"}</small></div>
      <button type="button" className={state?.workdir_ready === false ? "primary" : "secondary"} disabled={disabled} onClick={onWorkDirectory}>{state?.workdir_ready === false ? "先设置工作目录" : "管理工作目录"}</button>
    </section>
    {state && <div className="cc-summary"><span><strong>{readyCount}</strong> / {state.items.length - optionalCount} 项可以使用{optionalCount > 0 && ` · 另有 ${optionalCount} 项云端无需安装`}</span></div>}
    {preparationBlocked && <div className="cc-feedback" role="status"><p>制作设置有未保存的修改，请先保存后再准备组件。</p></div>}
    {error && <div className="cc-feedback is-error" role="alert"><p>{error}</p>{!authStopped.current && <button type="button" className="text-button" disabled={disabled} onClick={() => void refresh()}>重新读取状态</button>}</div>}
    {notice && <div className="cc-feedback" role="status"><p>{notice}</p></div>}
    {state?.workflow && <WorkflowReadiness report={state.workflow} disabled={disabled}
      onAction={action => action === "agent" ? onLocalAgent() : action === "integrations" ? onIntegrations() : onMediaSettings()} />}
    {!state && !error && <p className="cc-loading" role="status">正在读取本机组件状态…</p>}
    {state && <div className="cc-grid">{state.items.map(item => <article className={`cc-card is-${item.status}`} key={item.id} data-component={item.id} aria-label={item.title}>
      <header className="cc-card-heading"><h2>{item.title}</h2><span className={`cc-status is-${item.status}`}><i aria-hidden="true" />{statusNames[item.status]}</span></header>
      <p className="cc-description">{item.description}</p>
      <div className="cc-requirements">{Boolean(item.download_bytes && item.status !== "ready") && <span>完整组件约 {asrSetupSize(item.download_bytes!)}</span>}{Boolean(item.required_free_bytes && item.status !== "ready") && <span>预留 {asrSetupSize(item.required_free_bytes!)} 空间</span>}{item.version && <span>版本 {item.version}</span>}</div>
      {item.message && item.status !== "ready" && <p className="cc-item-message">{asrSetupMessage(item.message)}</p>}
      {item.job?.error && <div className="cc-item-error"><p>{item.job.error.message}</p><AsrSetupFailureDetails job={item.job} componentLabel={runtimeComponent(item) ? item.title : undefined} /></div>}
      {item.status === "running" && item.job && <AsrSetupProgress job={item.job} componentLabel={runtimeComponent(item) ? item.title : undefined} />}
      {item.path && <details className="cc-location"><summary>查看组件位置</summary><p>{item.path}</p></details>}
      <div className="cc-card-actions">
        {item.status === "running" && item.job ? <button type="button" className="secondary" disabled={disabled} onClick={() => void act(item, true)}>取消准备</button> : item.status === "running_other" ? <small>准备结束后会自动刷新。</small> : item.action === "prepare" && item.status !== "ready" && item.status !== "unavailable" ? <button type="button" className="primary" disabled={disabled || preparationBlocked || !state.workdir_ready || hasRunning} onClick={() => void act(item)}>{busy === item.id ? "正在提交…" : item.job ? runtimeComponent(item) ? "重新准备" : "继续准备" : "准备组件"}</button> : item.action !== "none" && item.action !== "prepare" ? <button type="button" className="secondary" disabled={disabled} onClick={() => open(item)}>{item.action === "open_agent" ? "打开 AI 写作工具设置" : item.action === "open_workbuddy" ? "打开 AI 工具连接" : "打开专用设置"}</button> : null}

        {item.action === "prepare" && !state.workdir_ready && item.status !== "ready" && !running(item) && <small>先确认工作目录，再准备组件。</small>}
      </div>
    </article>)}</div>}
    <p className="cc-footnote">下载完成后还需安装和检查，通过后才可使用。</p>
  </section>;
}
