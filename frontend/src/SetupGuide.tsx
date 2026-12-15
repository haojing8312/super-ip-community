import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { openDiagnostics } from "./SupportDiagnostics";
import { canRetryRead, readRetryDelays } from "./read-recovery";
import { asrSetupSize, asrSetupMessage } from "./AsrSetupProgress";
import SetupPlatformAccounts from "./SetupPlatformAccounts";
import SourcePlatformLogin, { type SourcePlatformState } from "./SourcePlatformLogin";
import "./setup-guide.css";
import { MigrationFailureNotice, RestartIssues, useWorkDirectoryRestart, type MigrationFailure } from "./WorkDirectoryRestart";

type Item = { id: string; title: string; status: string; message: string; action: string; evidence?: string;
  downloaded_bytes?: number; total_bytes?: number; bytes_per_second?: number };
type Run = { id: string; status: string; scope: Scope; items: Item[]; extras: Item[]; updated_at: string };
type Directory = { data_dir: string; change_allowed?: boolean; pending_data_dir?: string; requires_restart: boolean; welcome_needed?: boolean; migration_failure?: MigrationFailure | null };
type State = { welcome_needed: boolean; dismissed: boolean; busy_other: boolean; directory: Directory; run: Run | null; source_platform?: SourcePlatformState };
type Scope = "recommended" | "complete";
type Plan = { id: string; download_bytes: number; required_free_bytes: number; free_bytes: number | null; notice: string };
type Props = { active: boolean; mode?: "startup" | "page"; showEntry?: boolean; blocked?: boolean; accountId?: string; onAuthError: (error: unknown) => void;
  onNavigate: (action: string) => void; onDone?: () => void };
const busyStatuses = ["running", "cancelling"];
const itemLabels: Record<string, string> = { queued: "待准备", checking: "检查中", downloading: "下载中", installing: "安装中",
  configuring: "配置中", verifying: "试运行中", ready: "已通过", waiting_user: "需要操作", failed: "待重试",
  interrupted: "可继续", cancelled: "已取消", unsupported: "暂不支持", needs_check: "待复查", checked: "已检查" };

export default function SetupGuide({ active, mode = "page", showEntry = true, blocked = false, accountId, onAuthError, onNavigate, onDone }: Props) {
  const hintKey = `superip.setup-hint.hidden:${accountId || "default"}`;
  const [hintHidden, setHintHidden] = useState(() => {
    try { return localStorage.getItem(hintKey) === "1"; } catch { return false; }
  });
  const entryTrigger = useRef<HTMLButtonElement>(null);
  const [state, setState] = useState<State | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planError, setPlanError] = useScopedError();
  const [planRetrying, setPlanRetrying] = useState(false);
  const [scope, setScope] = useState<Scope>("recommended");
  const [open, setOpen] = useState(mode === "page");
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [readError, setReadError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [modelTest, setModelTest] = useState(false);
  const autoStarted = useRef(false);
  const [retry, setRetry] = useState(0);
  const [platformsOpen, setPlatformsOpen] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const mounted = useRef(true);
  const pending = useRef(false);
  const readId = useRef(0);
  const callbacks = useRef({ onAuthError, onNavigate, onDone });
  callbacks.current = { onAuthError, onNavigate, onDone };
  const running = !!state?.run && busyStatuses.includes(state.run.status);
  const disabled = !!busy || blocked || state?.busy_other || running;
  const directoryRestart = useWorkDirectoryRestart(blocked);

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; readId.current++; }; }, []);
  const fail = useCallback((reason: unknown) => {
    if (!mounted.current) return;
    if (reason instanceof ApiError && isAuthenticationError(reason)) callbacks.current.onAuthError(reason);
    else setError(reason instanceof Error ? reason : "暂时无法检查，请重试。");
  }, []);
  const read = useCallback(async () => {
    const id = ++readId.current;
    const result = await api<State>("/setup/status");
    if (mounted.current && id === readId.current) {
      setState(result);
      setReadError("");
      if (result.welcome_needed) setOpen(true);
    }
    return result;
  }, []);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let failures = 0;
    const poll = async () => {
      try { await read(); failures = 0; } catch (reason) {
        failures++;
        if (!cancelled) {
          if (reason instanceof ApiError && isAuthenticationError(reason)) fail(reason);
          else setReadError(reason instanceof Error ? reason : "暂时无法读取准备状态，请重试。");
        }
      }
      if (!cancelled) timer = setTimeout(() => void poll(), failures ? Math.min(30000, 2500 * 2 ** Math.min(failures, 4)) : 2500);
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); readId.current++; };
  }, [active, read, fail, retry]);
  useEffect(() => {
    if (!active || !open || running) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    let attempt = 0;
    const controller = new AbortController();
    setPlan(null);
    setPlanError(""); setPlanRetrying(false);
    const load = async () => {
      try {
        const result = await api<Plan>("/setup/plan", { method: "POST", body: JSON.stringify({ scope }),
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(60000)]) });
        if (!cancelled) { setPlan(result); setPlanError(""); setPlanRetrying(false); }
      } catch (reason) {
        if (cancelled) return;
        if (reason instanceof ApiError && isAuthenticationError(reason)) {
          setPlanError(reason); setPlanRetrying(false); fail(reason); return;
        }
        const retrying = canRetryRead(reason) && attempt < readRetryDelays.length;
        setPlanError(reason instanceof Error ? reason : "准备条件检查失败，请重试。");
        setPlanRetrying(retrying);
        if (retrying) timer = setTimeout(() => void load(), readRetryDelays[attempt++]);
      }
    };
    void load();
    return () => { cancelled = true; clearTimeout(timer); controller.abort(); };
  }, [active, open, running, scope, retry, state?.directory.data_dir, state?.directory.pending_data_dir, fail]);
  useLayoutEffect(() => {
    if (mode !== "startup" || !open || !active) return;
    const element = dialog.current;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    if (element && !element.open) element.showModal();
    return () => { element?.close(); if (previous?.isConnected) previous.focus(); };
  }, [mode, open, active]);

  async function act(label: string, operation: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true; setBusy(label); setError(""); setNotice("");
    try { await operation(); } catch (reason) { fail(reason); }
    finally { pending.current = false; if (mounted.current) setBusy(""); }
  }
  async function start(install: boolean) {
    if (!plan || disabled) return;
    await act("start", async () => {
      const next = await api<State>("/setup/runs", { method: "POST", body: JSON.stringify({ scope, plan_id: plan.id,
        request_id: crypto.randomUUID(), install, model_test: modelTest }), signal: AbortSignal.timeout(120000) });
      if (mounted.current) { setState(next); setRetry(value => value + 1); }
      window.dispatchEvent(new Event("speech-setup-changed"));
    });
  }
  async function later() {
    await act("later", async () => {
      const next = await api<State>("/setup/dismiss", { method: "POST" });
      if (mounted.current) { setState(next); setOpen(false); }
      callbacks.current.onDone?.();
    });
  }
  async function chooseDirectory() {
    await act("directory", async () => {
      if (!window.pywebview?.api.choose_directory) {
        if (mode === "startup") {
          const next = await api<State>("/setup/dismiss", { method: "POST" });
          if (mounted.current) { setState(next); setOpen(false); }
        }
        callbacks.current.onNavigate("directory"); return;
      }
      const chosen = await window.pywebview.api.choose_directory();
      if (!chosen) return;
      await api("/settings/work-directory", { method: "POST", body: JSON.stringify({ selected_directory: chosen }) });
      await api("/setup/resume-after-restart", { method: "POST" });
      await read();
      window.dispatchEvent(new Event("work-directory-changed"));
    });
  }
  async function itemAction(action: string) {
    if (action === "publishing") { setPlatformsOpen(true); return; }
    if (action === "login") {
      await act("login", async () => {
        const value = await api<{ message: string }>("/setup/agent-login", { method: "POST" });
        if (mounted.current) setNotice(value.message);
      });
    } else if (action === "retry" || action === "test_agent") {
      if (action === "test_agent") setModelTest(true);
      setRetry(value => value + 1);
      setNotice.failure("请点击下方“继续准备”，系统会重新检查并补齐未完成的项目。");
    } else {
      if (mode === "startup") await later();
      callbacks.current.onNavigate(action);
    }
  }
  useEffect(() => {
    if (!active || mode !== 'startup' || autoStarted.current || !state || !plan || disabled || state.directory.requires_restart) return;
    if (plan.free_bytes !== null && plan.free_bytes < plan.required_free_bytes) return;
    if (!state.welcome_needed && state.run?.status !== 'interrupted') return;
    autoStarted.current = true;
    void start(true);
  }, [active, mode, state, plan, disabled]);
  if (!active) return null;
  const needsAttention = !!state?.run && ["interrupted", "needs_attention", "needs_check"].includes(state.run.status);
  if (mode === "startup" && !open && !showEntry && !running && !needsAttention && !readError) return null;
  const entry = <div className="setup-entry setup-entry-compact" aria-label="创作工具准备">
    {!hintHidden && <span className="setup-entry-status" title={readError || (running ? "可以继续创作，工具准备会在后台继续。" : "自动检查写稿和视频工具，缺什么就补什么。")}>{readError ? "准备状态待检查" : running ? "工具准备中" : needsAttention ? "工具待准备" : "使用准备"}</span>}
    <button type="button" ref={entryTrigger} className="setup-entry-trigger" aria-haspopup="dialog" aria-expanded={open} onClick={() => { setOpen(true); setRetry(v => v + 1); }}>{running ? "查看进度" : "准备向导"}</button>
    {!hintHidden && <button type="button" className="setup-entry-close" aria-label="关闭准备提示" title="关闭准备提示，仍可通过准备向导查看" onClick={() => {
      setHintHidden(true);
      try { localStorage.setItem(hintKey, "1"); } catch { /* Keep dismissal for this session. */ }
      entryTrigger.current?.focus();
    }}>×</button>}
  </div>;
  if (mode === "startup" && !open) return entry;
  const passed = state?.run?.items.filter(item => item.status === "ready").length || 0;
  const complete = state?.run?.status === "ready";
  const restart = state?.directory.requires_restart;
  const content = <div className="setup-guide-content">
    <header><p className="setup-eyebrow">首次使用 · 环境中心</p>
      <h1 id="setup-guide-title">{complete ? "创作环境已准备好" : running ? "正在为你准备创作工具" : "欢迎使用超级 IP 工作台"}</h1>
      <p>{complete ? "可以开始写稿和 AI 剪辑；实际模型调用将在你开始创作时验证。" : "安装与配置由工作台自动完成，需要你登录时会在这里提示。"}</p>
    </header>
    <div className="setup-scroll-area">
    {!state ? <div className="setup-loading" role="status">正在读取准备状态…</div> : <>
      <section className="setup-location" aria-label="资料保存位置"><div><span>当前资料保存在</span><strong title={state.directory.data_dir}>{state.directory.data_dir}</strong>{state.directory.pending_data_dir && <><span>重启迁移后的位置</span><strong title={state.directory.pending_data_dir}>{state.directory.pending_data_dir}</strong></>}</div>
        {state.directory.change_allowed && <button type="button" disabled={disabled} onClick={() => void chooseDirectory()}>换个位置</button>}
      </section>
      <MigrationFailureNotice failure={state.directory.migration_failure} />
      {restart && <div className="setup-attention" role="status"><strong>新位置已选好，重启后继续准备</strong><p>重启时会复制并校验已保存的资料，原目录保留。</p>
        <button type="button" disabled={!!busy} onClick={() => void act("restart", async () => {
          await directoryRestart.restart();
        })}>重启并继续</button></div>}
      <RestartIssues tasks={directoryRestart.tasks} saveIssues={directoryRestart.saveIssues} />
      {!running && !restart && <details className="setup-options"><summary>高级检查选项</summary><label htmlFor={`setup-scope-${mode}`}>准备范围</label>
        <select id={`setup-scope-${mode}`} value={scope} disabled={disabled} onChange={event => setScope(event.target.value as Scope)}>
          <option value="recommended">日常创作（推荐）</option><option value="complete">全部功能检查</option>
        </select><p>{scope === "recommended" ? "准备写稿、视频读写和视频包装，并检查云端制作。" : "在日常创作基础上，检查 WorkBuddy、本机制作和平台账号待办。"}</p>
        <p>视频转写、逐字剪辑与去气口使用云端服务，无需下载语音组件，提交前会请你确认。</p>
        <label className="setup-test-choice"><input type="checkbox" checked={modelTest} disabled={disabled} onChange={event => setModelTest(event.target.checked)} />允许一次短 AI 回复测试（可能消耗少量模型额度）</label>
      </details>}
      {state.run && <section className="setup-results" aria-label="准备进度"><div className="setup-results-heading"><strong>{running ? "正在自动准备" : "本次检查结果"}</strong><span>{passed} / {state.run.items.length} 项已通过</span></div>
        <ol>{state.run.items.map((item, index) => <li key={item.id} data-status={item.status}>
          <span className="setup-step-number" aria-hidden="true">{item.status === "ready" ? "✓" : index + 1}</span>
          <div className="setup-step-body"><div><strong>{item.title}</strong><span className="setup-status">{itemLabels[item.status] || item.status}</span></div><p>{asrSetupMessage(item.message)}</p>
            {item.status === "downloading" && !!item.total_bytes && <div className="setup-download"><progress max={item.total_bytes} value={item.downloaded_bytes || 0} /><span>{asrSetupSize(item.downloaded_bytes || 0)} / {asrSetupSize(item.total_bytes)}{item.bytes_per_second ? ` · ${asrSetupSize(item.bytes_per_second)}/秒` : ""}</span></div>}
          </div>
          {["login", "agent", "media", "updates", "directory"].includes(item.action) && <button type="button" disabled={!!busy} onClick={() => void itemAction(item.action)}>{item.action === "login" ? "去登录" : item.action === "updates" ? "修复客户端" : "去处理"}</button>}
        </li>)}</ol>
      </section>}
      <SourcePlatformLogin state={state.source_platform} directoryReady={!state.directory.requires_restart && !state.directory.welcome_needed}
        onAuthError={onAuthError} onChanged={() => void read().catch(fail)} />
      {!!state.run?.extras.length && <details className="setup-extras" open={scope === "complete"}><summary>其他能力与待办（{state.run.extras.length}）</summary>
        {state.run.extras.map(item => <div key={item.id}><strong>{item.title}</strong><p>{item.message}</p><button type="button" onClick={() => void itemAction(item.action)}>查看</button></div>)}
      </details>}
      {platformsOpen && <SetupPlatformAccounts onAuthError={onAuthError} />}
      {!running && plan && !complete && <p className="setup-size">基础组件预计约 {asrSetupSize(plan.download_bytes)}，建议预留 {asrSetupSize(plan.required_free_bytes)}。CodeBuddy 和缺失的浏览器由工作台自动准备，已有可用组件会复用。</p>}
      {blocked && <p className="setup-attention">你有尚未保存的 AI 或制作设置。请先保存或恢复设置，再开始准备。</p>}
      {state.busy_other && <p className="setup-attention">另一位用户正在准备这台电脑，完成后可继续检查你的账号。</p>}
    </>}
    {(error || planError || readError) && <div className="setup-error" role="alert"><p>{error || planError || readError}</p>{planRetrying && <p>连接暂时中断，正在自动重试检查。</p>}<button type="button" disabled={!!busy} onClick={() => { setError(""); setReadError(""); setRetry(v => v + 1); }}>重新读取</button></div>}
    {notice && <p className="setup-notice" role="status">{notice}</p>}
    </div>
    <footer>
      {running ? <><button type="button" className="setup-primary" disabled={!!busy} onClick={() => void later()}>继续使用工作台</button>
        <button type="button" disabled={!!busy || state?.run?.status === "cancelling"} onClick={() => void act("cancel", async () => {
          await api(`/setup/runs/${state!.run!.id}/cancel`, { method: "POST" }); await read();
        })}>{state?.run?.status === "cancelling" ? "正在安全停止…" : "取消准备"}</button></>
        : complete ? <><button type="button" className="setup-primary" disabled={!!busy || restart || blocked} onClick={() => void (async () => { await later(); if (mode === 'startup') callbacks.current.onNavigate('first-edit'); })()}>开始创作</button>
          <button type="button" disabled={disabled || !plan} onClick={() => void start(false)}>重新检查</button></>
        : <><button type="button" className="setup-primary" disabled={disabled || !plan || restart || (plan.free_bytes !== null && plan.free_bytes < plan.required_free_bytes)} onClick={() => void start(true)}>{busy === "start" ? "正在开始…" : !plan ? planError ? planRetrying ? "等待连接恢复…" : "检查未完成" : "正在检查准备条件…" : state?.run ? "继续准备" : "开始自动准备"}</button>
          <button type="button" disabled={!!busy} onClick={() => void later()}>稍后再说</button></>}
      <button type="button" className="setup-report" disabled={!!busy} onClick={() => { setOpen(false); openDiagnostics(); }}>帮助与诊断</button>
    </footer>
    {!running && plan?.free_bytes !== null && plan && plan.free_bytes < plan.required_free_bytes && <p className="setup-error">当前磁盘空间不足，请换个保存位置或释放空间后重试。</p>}
    <p className="setup-footnote">准备不会上传或发布你的作品。登录、付费制作和平台发布由你本人确认。</p>
  </div>;
  return mode === "startup" ? <>{entry}<dialog ref={dialog} className="setup-guide setup-guide-dialog" aria-labelledby="setup-guide-title" onCancel={event => { event.preventDefault(); if (!busy) void later(); }}>{content}</dialog></>
    : <section className="setup-guide" aria-label="使用准备与环境中心">{content}</section>;
}
