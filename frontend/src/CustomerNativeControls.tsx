import { isAuthenticationError } from "./feedback-policy";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import AsrSetupProgress, { AsrSetupFailureDetails, asrSetupSize, type AsrSetupJob } from "./AsrSetupProgress";

type Entry = "updates" | "settings" | "knowledge";
type CustomerComponent = {
  id: string;
  status: "ready" | "not_ready" | "running" | "running_other" | "unavailable" | "error";
  download_bytes?: number;
  required_free_bytes?: number;
  workdir_ready?: boolean;
  workdir_message?: string;
  message?: string;
  job?: AsrSetupJob | null;
};
type NativeState = {
  available: boolean;
  opened: boolean;
  monitoring: boolean;
  phase: "closed" | "starting" | "open" | "listening" | "stopping" | "failed";
  channel: "personal" | "enterprise" | "whatsapp" | null;
  target_selected: boolean;
  message: string;
  navigation: { entry: Entry; id: string } | null;
  component?: CustomerComponent;
};
type Props = { active: boolean; onAuthError: (error: unknown) => void; onNavigate: (entry: Entry) => void };
const entries = [
  ["agents", "回复智能体"], ["knowledge", "客服知识设置"], ["scheduled", "定时任务"], ["outreach", "主动触达"],
  ["profiles", "客户画像"], ["history", "聊天记录"], ["reports", "触达报告"], ["replay", "操作回放"],
  ["workflow", "扩展工作流"], ["automation", "自动化与诊断"],
];
const phases = { closed: "未打开", starting: "正在打开", open: "窗口已打开", listening: "正在监听", stopping: "正在关闭", failed: "需要重新打开" };
const channels = { personal: "微信", enterprise: "企业微信", whatsapp: "WhatsApp" };

export default function CustomerNativeControls({ active, onAuthError, onNavigate }: Props) {
  const [state, setState] = useState<NativeState | null>(null);
  const [operation, setOperation] = useState<"opening" | "closing" | "preparing" | "cancelling" | null>(null);
  const [failure, setFailure] = useState("");
  const [offline, setOffline] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const generation = useRef(0);
  const mounted = useRef(false);
  const pending = useRef(false);
  const authStopped = useRef(false);
  const navigation = useRef("");
  const failureKind = useRef<"connection" | "operation" | "preparation">("connection");
  const callbacks = useRef({ onAuthError, onNavigate });
  callbacks.current = { onAuthError, onNavigate };
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);

  function showError(value: unknown, kind: "connection" | "operation" | "preparation" = "connection") {
    failureKind.current = kind;
    setFailure(value instanceof Error ? value.message : "客服操作未完成，请重试。");
    if (value instanceof ApiError && isAuthenticationError(value) && !authStopped.current) {
      authStopped.current = true;
      callbacks.current.onAuthError(value);
    }
  }
  function accept(result: NativeState) {
    setState(result);
    setOffline(false);
    if (failureKind.current === "connection" || (failureKind.current === "preparation" && result.component && ["ready", "running", "running_other"].includes(result.component.status))) setFailure("");
    if (result.navigation && result.navigation.id !== navigation.current) {
      const target = result.navigation;
      navigation.current = target.id;
      void api("/customer-native/navigation/ack", { method: "POST", body: JSON.stringify({ id: target.id }) })
        .then(() => { if (mounted.current) callbacks.current.onNavigate(target.entry); })
        .catch(value => { navigation.current = ""; if (mounted.current) showError(value); });
    }
  }

  useEffect(() => {
    let disposed = false;
    let timer: number;
    generation.current += 1;
    const controller = new AbortController();
    async function poll() {
      const revision = generation.current;
      if (authStopped.current) return;
      if (!pending.current) {
        try {
          const result = await api<NativeState>("/customer-native/status", { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]) });
          if (!disposed && revision === generation.current) accept(result);
        } catch (value) {
          if (!disposed && revision === generation.current) { setOffline(true); showError(value); }
        }
      }
      if (!disposed && !authStopped.current) timer = window.setTimeout(() => void poll(), 3000);
    }
    if (active || state?.opened) void poll();
    return () => { disposed = true; generation.current += 1; controller.abort(); window.clearTimeout(timer); };
  }, [active, refreshKey, state?.opened]);

  useEffect(() => {
    const recheck = () => { if (!pending.current && !authStopped.current) setRefreshKey(key => key + 1); };
    window.addEventListener("runtime-components-changed", recheck);
    window.addEventListener("work-directory-changed", recheck);
    return () => {
      window.removeEventListener("runtime-components-changed", recheck);
      window.removeEventListener("work-directory-changed", recheck);
    };
  }, []);

  async function operate(entry: string | null) {
    if (pending.current || authStopped.current || (entry && (!state?.available || (state.component && state.component.status !== "ready")))) return;
    pending.current = true;
    const revision = ++generation.current;
    setOperation(entry ? "opening" : "closing");
    setFailure("");
    try {
      const result = await api<NativeState>(entry ? "/customer-native/launch" : "/customer-native/stop", {
        method: "POST", body: JSON.stringify(entry ? { entry } : {}), signal: AbortSignal.timeout(60000),
      });
      if (mounted.current && revision === generation.current) accept(result);
    } catch (value) {
      if (revision === generation.current) {
        const unavailable = value instanceof ApiError && value.status === 0;
        setOffline(unavailable);
        showError(value, unavailable ? "connection" : "operation");
      }
    } finally {
      pending.current = false;
      if (mounted.current) {
        setOperation(null);
        if (revision === generation.current) setRefreshKey(key => key + 1);
      }
    }
  }

  async function prepare(cancel = false) {
    const component = state?.component;
    if (pending.current || authStopped.current || !component || offline) return;
    if (cancel ? component.status !== "running" : component.workdir_ready !== true || !["not_ready", "error"].includes(component.status)) return;
    pending.current = true;
    const revision = ++generation.current;
    setOperation(cancel ? "cancelling" : "preparing");
    setFailure("");
    try {
      await api(`/components/customer-service/${cancel ? "cancel" : "prepare"}`, { method: "POST", signal: AbortSignal.timeout(cancel ? 20000 : 120000) });
      window.dispatchEvent(new Event("runtime-components-changed"));
    } catch (value) {
      if (mounted.current && revision === generation.current) showError(value, "preparation");
    } finally {
      pending.current = false;
      // A lost response can still mean the service accepted the request.
      if (mounted.current) { setOperation(null); setRefreshKey(key => key + 1); }
    }
  }

  const component = state?.component;
  const needsComponent = !!component && component.status !== "ready";
  const preparing = component?.status === "running" || component?.status === "running_other";
  const busy = !!operation || state?.phase === "starting" || state?.phase === "stopping" || authStopped.current;
  const disabled = busy || offline || !state?.available || needsComponent;
  const phase = operation === "opening" ? "正在打开" : operation === "closing" ? "正在关闭" : offline ? "状态暂不可用" : preparing ? "正在准备客服组件" : component?.status === "unavailable" ? "客服组件暂不可下载" : component?.status === "error" ? "客服组件需要重新准备" : needsComponent ? "客服组件待准备" : state ? phases[state.phase] : "正在读取状态";
  const channel = state?.channel ? channels[state.channel] : "聊天";
  const hint = offline ? "连接恢复后会自动更新状态，也可以点击重试。"
    : needsComponent ? "首次使用多渠道接待需要下载客服组件。"
    : state?.monitoring ? `${channel}监听正在运行，请在客服窗口查看会话与回复模式。`
    : state?.opened ? state.target_selected ? `已选择${channel}窗口，请在客服窗口确认回复模式后启动监听。` : "请选择需要接待的聊天窗口，确认回复模式后启动监听。"
    : "可选择微信、企业微信或 WhatsApp 窗口。首次使用建议先查看辅助回复，再开启自动接待。";

  return <section className="cs-native-panel cs-panel" aria-label="多渠道客服">
    <header><div><h2>多渠道接待</h2><p className="cs-hint">{hint}</p></div><span className="cs-native-status" role="status" aria-live="polite">{phase}</span></header>
    {(offline || failure || (!needsComponent && state?.message)) && <div className="cs-alert cs-error" role="alert">
      <span>{offline || failure ? failure : state?.message}</span>
      {offline && !authStopped.current && <button type="button" disabled={!!operation} onClick={() => { setFailure(""); setRefreshKey(key => key + 1); }}>重试连接</button>}
    </div>}
    {needsComponent && <div data-component="customer-service">
      {Boolean(component.download_bytes || component.required_free_bytes) && <p className="cs-hint">{[
        component.download_bytes ? `需要下载约 ${asrSetupSize(component.download_bytes)}` : "",
        component.required_free_bytes ? `请预留 ${asrSetupSize(component.required_free_bytes)} 空间` : "",
      ].filter(Boolean).join(" · ")}</p>}
      {(component.workdir_ready === false || component.message || component.job?.error) && <div className={`cs-alert ${component.job?.error || component.status === "error" ? "cs-error" : ""}`} role={component.job?.error || component.status === "error" ? "alert" : "status"}>
        <div>{component.workdir_ready === false ? component.workdir_message || "请先设置用于保存组件的工作目录。" : component.job?.error?.message || component.message}<AsrSetupFailureDetails job={component.job} componentLabel="客服组件" /></div>
        {component.workdir_ready === false && <button type="button" disabled={busy} onClick={() => callbacks.current.onNavigate("settings")}>设置工作目录</button>}
      </div>}
      {component.status === "running" && component.job && <AsrSetupProgress job={component.job} componentLabel="客服组件" />}
      <div className="cs-native-primary">
        {component.status === "running" ? <button type="button" disabled={busy || offline} onClick={() => void prepare(true)}>{operation === "cancelling" ? "正在取消…" : "取消准备"}</button>
          : component.status === "running_other" ? <p className="cs-hint" role="status">组件正在准备，完成后会自动刷新。</p>
          : ["not_ready", "error"].includes(component.status) ? <button type="button" className="primary" disabled={busy || offline || component.workdir_ready !== true} onClick={() => void prepare()}>{operation === "preparing" ? "正在提交…" : component.job ? "重新准备客服组件" : "准备客服组件"}</button> : null}
      </div>
    </div>}
    {state && !state.available && !component && <p className="cs-alert">客服组件尚不可用，请在软件更新中检查安装。</p>}
    <div className="cs-native-primary">
      <button type="button" className="primary" disabled={disabled} onClick={() => void operate("monitor")}>{operation === "opening" ? "正在打开…" : state?.opened ? "返回接待窗口" : "打开接待窗口"}</button>
      <button type="button" disabled={disabled} onClick={() => void operate("overview")}>客服工作台</button>
      {state?.opened && <button type="button" disabled={busy} onClick={() => void operate(null)}>{operation === "closing" ? "正在关闭…" : "停止并关闭客服"}</button>}
    </div>
    <div className="cs-native-entries">{entries.map(([entry, label]) => <button type="button" key={entry} disabled={disabled} onClick={() => void operate(entry)}>{label}</button>)}</div>
    <p className="cs-hint">退出当前登录后，客服窗口会关闭。回复使用企业知识中已启用的版本。企业微信官方授权与标签同步暂不可用。</p>
  </section>;
}
