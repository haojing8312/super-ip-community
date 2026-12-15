import { notify } from "./Notifications";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError, IntegrationSetting } from "./api";
import SoftwareUpdate from "./SoftwareUpdate";
import { useConfirmDialog } from "./ConfirmDialog";
import { LocalAgentSettings } from "./LocalAgent";
import ComponentCenter from "./ComponentCenter";
import SetupGuide from "./SetupGuide";
import { DiagnosticPanel, type DiagnosticContext } from "./SupportDiagnostics";
import AgentConnections from "./AgentConnections";
import { AITOEARN_UI_ENABLED } from "./publishing-features";
import "./unified-settings.css";
import { MigrationFailureNotice, RestartIssues, useWorkDirectoryRestart, type MigrationFailure } from "./WorkDirectoryRestart";

import CommunityKeys from "./CommunityKeys";
export type SettingsSection = "keys" | "connections" | "local" | "tools" | "components" | "storage" | "updates" | "diagnostics";

type WorkDirectoryStatus = {
  data_dir: string;
  selected_directory: string;
  pending_directory: string | null;
  pending_data_dir: string | null;
  requires_restart: boolean;
  migration_failure?: MigrationFailure | null;
  env_override: boolean;
  change_allowed?: boolean;
  restriction_reason?: "environment_override" | "restricted_service" | null;
};

type Props = {
  userId: string;
  active: boolean;
  section: SettingsSection;
  onSectionChange: (section: SettingsSection) => void;
  onAuthError: (error: unknown) => void;
  onOpenMediaSettings: () => void;
  onOpenConnection: () => void;
  onOpenPublishing?: () => void;
  onBack?: () => void;
  backLabel?: string;
  preparationBlocked?: boolean;
  onAgentDraftDirtyChange?: (dirty: boolean) => void;
};

const statusNames: Record<IntegrationSetting["status"], string> = {
  not_configured: "未配置",
  saved: "待测试",
  connected: "已连接",
  failed: "连接异常",
};

function Icon({ name }: { name: "shield" | "key" | "eye" | "external" | "refresh" | "trash" | "check" | "warning" | "chevron" | "device" | "link" | "back" }) {
  const paths = {
    shield: <><path d="M12 3 5 6v5c0 4.7 2.8 8 7 10 4.2-2 7-5.3 7-10V6l-7-3Z"/><path d="m9.5 12 1.7 1.8 3.6-4"/></>,
    key: <><circle cx="8" cy="15" r="4"/><path d="m11 12 8-8m-3 3 2 2m-5 1 2 2"/></>,
    eye: <><path d="M2.5 12s3.4-5 9.5-5 9.5 5 9.5 5-3.4 5-9.5 5-9.5-5-9.5-5Z"/><circle cx="12" cy="12" r="2.5"/></>,
    external: <><path d="M14 4h6v6m0-6-9 9"/><path d="M20 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h5"/></>,
    refresh: <><path d="M20 7v5h-5"/><path d="M18.2 16a8 8 0 1 1 .2-8.2L20 12"/></>,
    trash: <><path d="M4 7h16m-10 4v6m4-6v6M9 7l1-3h4l1 3m3 0-1 14H7L6 7"/></>,
    check: <path d="m5 12 4 4L19 6"/>,
    warning: <><path d="M12 3 2.7 20h18.6L12 3Z"/><path d="M12 9v4m0 3h.01"/></>,
    chevron: <path d="m9 6 6 6-6 6"/>,
    device: <><rect x="4" y="4" width="16" height="12" rx="2"/><path d="M8 20h8m-4-4v4"/></>,
    link: <><path d="m9 15-2 2a4 4 0 0 1-6-6l3-3a4 4 0 0 1 5.5-.3"/><path d="m15 9 2-2a4 4 0 0 1 6 6l-3 3a4 4 0 0 1-5.5.3M8 12h8"/></>,
    back: <><path d="m10 5-7 7 7 7M3 12h18"/></>,
  };
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">{paths[name]}</svg>;
}

function readableTime(value: string | null) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "" : date.toLocaleString("zh-CN", { hour12: false });
}

function IntegrationCard({ item, active, onReload, onAuthError }: {
  item: IntegrationSetting;
  active: boolean;
  onReload: () => Promise<void>;
  onAuthError: (error: unknown) => void;
}) {
  const confirm = useConfirmDialog(active);
  const [apiKey, setApiKey] = useState("");
  const [baseUrl, setBaseUrl] = useState(item.base_url);
  const [showKey, setShowKey] = useState(false);
  const [busy, setBusy] = useState<"save" | "test" | "remove" | "">("");
  const [feedback, updateFeedback] = useState<{ tone: "success" | "error"; text: string } | null>(null);
  const setFeedback = (value: typeof feedback) => {
    if (value?.tone === "success") { notify(value.text, "success", `integration:${item.id}:${value.text}`); updateFeedback(null); }
    else updateFeedback(value);
  };

  useEffect(() => {
    setBaseUrl(item.base_url);
    setApiKey("");
  }, [item.base_url, item.updated_at]);

  const act = async (kind: typeof busy, task: () => Promise<{ message?: string }>, reload = true) => {
    setBusy(kind);
    setFeedback(null);
    try {
      const result = await task();
      setFeedback({ tone: "success", text: result.message || "操作成功" });
      if (reload) await onReload();
    } catch (error) {
      if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
      else setFeedback({ tone: "error", text: error instanceof Error ? error.message : "操作未完成，请重试。" });
    } finally {
      setBusy("");
    }
  };

  const saveAndTest = () => {
    if (!item.configured && !apiKey.trim()) {
      setFeedback({ tone: "error", text: "请先填写 API Key。" });
      return;
    }
    void act("save", async () => {
      await api(`/settings/integrations/${item.id}`, {
        method: "PUT",
        body: JSON.stringify({ api_key: apiKey.trim() || null, base_url: baseUrl }),
      });
      const result = await api<{ message: string }>(`/settings/integrations/${item.id}/test`, {
        method: "POST",
        body: JSON.stringify({ base_url: baseUrl }),
      });
      setApiKey("");
      return result;
    });
  };

  const test = () => void act("test", () => api<{ message: string }>(`/settings/integrations/${item.id}/test`, {
    method: "POST",
    body: JSON.stringify({ api_key: apiKey.trim() || null, base_url: baseUrl }),
  }), item.configured && !apiKey.trim());

  const remove = async () => {
    if (!await confirm({ title: `移除 ${item.name} 配置？`, message: "这会删除当前工作台账号在本机保存的连接配置。之后需要重新填写密钥才能连接。", note: "第三方平台账号不会被注销。", cancelLabel: "保留配置", confirmLabel: "移除配置", tone: "danger" })) return;
    void act("remove", async () => {
      await api(`/settings/integrations/${item.id}`, { method: "DELETE" });
      setApiKey("");
      return { message: "连接配置已从当前账号移除" };
    });
  };

  const disabled = Boolean(busy);
  return <article className="integration-card">
    <header className="integration-summary">
      <div className="integration-identity">
        <span className="provider-mark" aria-hidden="true">A</span>
        <div><div className="integration-title"><h2>{item.name}</h2><span className={`integration-status is-${item.status}`}><i />{statusNames[item.status]}</span></div><p>{item.description}</p></div>
      </div>
      <a href={item.help_url} target="_blank" rel="noreferrer" className="settings-doc-link">接入文档 <Icon name="external" /></a>
    </header>
    <div className="integration-fields">
      <div className="settings-field key-field">
        <label htmlFor={`${item.id}-key`}>{item.credential_label}</label>
        <div className="key-input"><Icon name="key"/><input id={`${item.id}-key`} type={showKey ? "text" : "password"} autoComplete="off" spellCheck={false} value={apiKey} onChange={event => { setApiKey(event.target.value); setFeedback(null); }} placeholder={item.configured ? `${item.masked_credential} · 留空则保持现有密钥` : "粘贴你在 AiToEarn 设置中创建的 API Key"}/><button type="button" aria-label={showKey ? "隐藏 API Key" : "显示 API Key"} onClick={() => setShowKey(value => !value)}><Icon name="eye"/></button></div>
        <small>密钥加密保存在本机，仅供当前工作台账号使用。</small>
      </div>
      <div className="settings-field">
        <label htmlFor={`${item.id}-region`}>服务区域</label>
        <select id={`${item.id}-region`} value={baseUrl} onChange={event => { setBaseUrl(event.target.value); setFeedback(null); }}>{item.base_urls.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}</select>
        <small>API Key 与注册区域必须一致。</small>
      </div>
    </div>
    <footer className="integration-footer">
      <div className="integration-feedback" aria-live="polite">
        {feedback ? <span className={feedback.tone}><Icon name={feedback.tone === "success" ? "check" : "warning"}/>{feedback.text}</span> : <span>{item.status_message}</span>}
        {item.last_tested_at && <small>最近测试：{readableTime(item.last_tested_at)}</small>}
      </div>
      <div className="integration-actions">
        {item.configured ? <button type="button" className="settings-action danger" disabled={disabled} onClick={remove}><Icon name="trash"/>移除</button> : <a className="settings-action" href={baseUrl === "https://aitoearn.ai/api" ? "https://aitoearn.ai/" : item.signup_url} target="_blank" rel="noreferrer">申请 Key <Icon name="chevron"/></a>}
        <button type="button" className="settings-action" disabled={disabled || (!item.configured && !apiKey.trim())} onClick={test}><Icon name="refresh"/>{busy === "test" ? "测试中…" : "仅测试"}</button>
        <button type="button" className="settings-action primary" disabled={disabled || (!item.configured && !apiKey.trim())} onClick={saveAndTest}><Icon name="shield"/>{busy === "save" ? "保存并测试中…" : "保存并测试"}</button>
      </div>
    </footer>
  </article>;
}

const sectionContent: Record<SettingsSection, { title: string; description: string }> = {
  keys: { title: "API Key 管理", description: "配置配音、语音识别和形象服务。密钥保存在本机，按需要填写。" },
  tools: { title: "AI 工具连接", description: "管理 WorkBuddy、Codex 与工作台的连接。" },
  connections: { title: "发布服务", description: "连接 AiToEarn 发布平台：填写账号中的 API Key，再保存并测试连接。" },
  local: { title: "AI 与视频工具", description: "选择写作与分析用的 AI 助手，配置数字人视频工具，或连接 WorkBuddy。" },
  components: { title: "组件与依赖", description: "统一查看本机组件，按功能准备、检查或修复环境，下载与缓存保存在工作目录。" },
  storage: { title: "工作目录", description: "查看资料实际保存位置，并选择今后的本地工作目录。" },
  updates: { title: "软件更新", description: "查看当前版本和更新内容，保持工作台处于最新状态。" },
  diagnostics: { title: "帮助与诊断", description: "收集发生问题时的相关资料，交给支持人员核查。" },
};

export default function SettingsCenter({ userId, active, section: requestedSection, onSectionChange, onAuthError, onOpenMediaSettings, onOpenConnection, onOpenPublishing, onBack, backLabel = "返回工作台", preparationBlocked = false, onAgentDraftDirtyChange }: Props) {
  const section = !AITOEARN_UI_ENABLED && requestedSection === "connections" ? "tools" : requestedSection;
  const confirmRestart = useConfirmDialog(active && section === "storage");
  const directoryRestart = useWorkDirectoryRestart(preparationBlocked);
  const [localOpened, setLocalOpened] = useState(section === "local");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [diagnosticContext, setDiagnosticContext] = useState<DiagnosticContext>();
  useEffect(() => {
    const open = (event: Event) => setDiagnosticContext((event as CustomEvent<DiagnosticContext>).detail || undefined);
    window.addEventListener("superip-open-diagnostics", open);
    return () => window.removeEventListener("superip-open-diagnostics", open);
  }, []);
  const [items, setItems] = useState<IntegrationSetting[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const [workDirectory, setWorkDirectory] = useState<WorkDirectoryStatus | null>(null);
  const [directoryDraft, setDirectoryDraft] = useState("");
  const [directoryBusy, setDirectoryBusy] = useState(false);
  const [directoryError, setDirectoryError] = useScopedError();
  const [directoryNotice, setDirectoryNotice] = useState("");
  const directoryLocked = workDirectory?.change_allowed === false || workDirectory?.env_override === true;

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const result = await api<{ items: IntegrationSetting[] }>("/settings/integrations");
      setItems(result.items);
      setError("");
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "无法读取连接配置。");
    } finally {
      setLoading(false);
    }
  }, [onAuthError]);

  useEffect(() => { if (AITOEARN_UI_ENABLED && active && section === "connections") void load(); }, [active, section, load]);
  useEffect(() => { if (section === "local") setLocalOpened(true); }, [section]);
  const configured = useMemo(() => items.filter(item => item.configured).length, [items]);

  const loadWorkDirectory = useCallback(async () => {
    setDirectoryBusy(true);
    setDirectoryError("");
    try {
      const result = await api<WorkDirectoryStatus>("/settings/work-directory");
      setWorkDirectory(result);
      setDirectoryDraft(result.pending_directory || result.selected_directory);
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setDirectoryError(reason instanceof Error ? reason : "无法读取工作目录。请重试。");
    } finally {
      setDirectoryBusy(false);
    }
  }, [onAuthError]);

  useEffect(() => { if (active && section === "storage") void loadWorkDirectory(); }, [active, section, loadWorkDirectory]);

  const chooseWorkDirectory = async () => {
    try {
      const chosen = await window.pywebview?.api.choose_directory();
      if (chosen) { setDirectoryDraft(chosen); setDirectoryError(""); setDirectoryNotice(""); }
    } catch (reason) {
      setDirectoryError(reason instanceof Error ? reason : "无法打开目录选择器，请直接填写绝对路径。");
    }
  };

  const restartWorkDirectory = async (status: WorkDirectoryStatus) => {
    if (!status.requires_restart || !status.pending_data_dir) return;
    try { if (!await directoryRestart.check()) return; }
    catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setDirectoryError(reason instanceof Error ? reason : "无法检查正在运行的任务，请重试。");
      return;
    }
    if (!window.pywebview?.api.restart_workbench) {
      setDirectoryNotice("已保存待生效目录。请完全退出桌面工作台并重新打开，届时会迁移资料。");
      return;
    }
    const approved = await confirmRestart({
      title: "现在重启并迁移资料？",
      message: `新工作目录已保存：${status.pending_data_dir}\n\n重启后会复制并校验已保存的资料，再启用新位置。`,
      confirmLabel: "立即重启",
      cancelLabel: "稍后重启",
      note: "原目录会保留。若还有其他工作台窗口或软件更新正在进行，请先处理后再重试。",
    });
    if (!approved) return;
    setDirectoryBusy(true);
    setDirectoryError("");
    setDirectoryNotice("正在安全关闭后台并重新打开工作台…");
    try {
      if (!await directoryRestart.restart()) setDirectoryNotice("");
    } catch (reason) {
      setDirectoryError(reason instanceof Error ? reason : "自动重启未完成，请稍后重试。");
      setDirectoryNotice("新工作目录已保存，仍会在下次正常启动时迁移。");
    } finally {
      setDirectoryBusy(false);
    }
  };

  const saveWorkDirectory = async () => {
    if (!directoryDraft.trim()) { setDirectoryError("请选择工作目录。"); return; }
    setDirectoryBusy(true);
    setDirectoryError("");
    setDirectoryNotice("");
    let saved: WorkDirectoryStatus | null = null;
    try {
      const result = await api<WorkDirectoryStatus>("/settings/work-directory", {
        method: "POST",
        body: JSON.stringify({ selected_directory: directoryDraft.trim() }),
      });
      setWorkDirectory(result);
      setDirectoryDraft(result.pending_directory || result.selected_directory);
      saved = result;
      window.dispatchEvent(new Event("work-directory-changed"));
      setDirectoryNotice(result.requires_restart
        ? "已记录新工作目录。可立即重启迁移资料，也可稍后重启。"
        : "当前工作目录已保留。移至工作目录中的现有资料不会被删除。");
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setDirectoryError(reason instanceof Error ? reason : "无法保存工作目录。");
    } finally {
      setDirectoryBusy(false);
    }
    if (saved?.requires_restart) await restartWorkDirectory(saved);
  };

  return <section className="settings-center unified-settings" aria-labelledby={section === "components" ? undefined : "settings-title"} aria-label={section === "components" ? "设置中心" : undefined}>
    <div className="settings-layout">
      <aside className="settings-sidebar" aria-label="设置中心">
      <header className="settings-sidebar-heading"><h2>设置中心</h2><p>管理连接与制作工具</p></header>
      <nav className="settings-index" aria-label="设置分类">
        <button type="button" aria-pressed={section === "keys"} className={section === "keys" ? "active" : ""} onClick={() => onSectionChange("keys")}><Icon name="shield"/><span>API Key 管理</span></button>
        <button type="button" aria-pressed={section === "tools"} className={section === "tools" ? "active" : ""} onClick={() => onSectionChange("tools")}><Icon name="link"/><span>AI 工具连接</span></button>
        {AITOEARN_UI_ENABLED && <button type="button" aria-pressed={section === "connections"} className={section === "connections" ? "active" : ""} onClick={() => onSectionChange("connections")}><Icon name="link"/><span>发布服务</span></button>}
        <button type="button" aria-pressed={section === "local"} className={section === "local" ? "active" : ""} onClick={() => onSectionChange("local")}><Icon name="device"/><span>AI 与视频工具</span></button>
        <button type="button" aria-pressed={section === "components"} className={section === "components" ? "active" : ""} onClick={() => onSectionChange("components")}><Icon name="device"/><span>使用准备与检查</span></button>
        <button type="button" aria-pressed={section === "storage"} className={section === "storage" ? "active" : ""} onClick={() => onSectionChange("storage")}><Icon name="device"/><span>工作目录</span></button>

        <button type="button" aria-pressed={section === "diagnostics"} className={section === "diagnostics" ? "active" : ""} onClick={() => onSectionChange("diagnostics")}><Icon name="warning"/><span>帮助与诊断</span></button>
      </nav>
      {onBack && <button type="button" className="settings-back" onClick={onBack}><span><Icon name="back"/></span>{backLabel}</button>}
      </aside>
      <div className="settings-content">
        {section !== "components" && <header className="settings-page-heading"><h1 id="settings-title">{sectionContent[section].title}</h1><p>{sectionContent[section].description}</p></header>}
        {section === "tools" && <AgentConnections userId={userId} active={active} onAuthError={onAuthError} />}
        {section === "diagnostics" && active && <DiagnosticPanel context={diagnosticContext} />}
        {AITOEARN_UI_ENABLED && <div hidden={section !== "connections"}>
          {onOpenPublishing && <div className="settings-section-heading"><p>抖音、小红书、视频号等平台账号统一在多渠道发布中管理。</p><button type="button" className="secondary" onClick={onOpenPublishing}>管理平台账号</button></div>}
          {!loading && !error && <div className="settings-section-heading"><span>已配置 {configured}/{items.length}</span></div>}
          {loading && !items.length && <div className="settings-state" role="status">正在读取连接配置…</div>}
          {error && <div className="settings-state error" role="alert"><Icon name="warning"/><span>{error}</span><button type="button" onClick={() => void load()}>重试</button></div>}
          <div className="settings-integrations">{items.map(item => <IntegrationCard key={item.id} item={item} active={active && section === "connections"} onReload={load} onAuthError={onAuthError}/>)}{!loading && !error && !items.length && <div className="settings-state">暂无可配置的服务。</div>}</div>
          <details className="settings-security"><summary><Icon name="shield"/>密钥如何保存</summary><p>密钥按工作台账号隔离，使用 Windows 当前用户加密保存，不写入安装包、日志或内容工作区。</p></details>
        </div>}
        {active && section === "keys" && <CommunityKeys />}
        <div hidden={section !== "local"}>
          {(localOpened || section === "local") && <>
          <div className="local-setting-grid">
            <LocalAgentSettings active={active && section === "local"} onAuthError={onAuthError} onDraftDirtyChange={onAgentDraftDirtyChange} />
            <div className="settings-local-tools">
            <article className="panel local-setting-card"><span className="settings-tool-icon"><Icon name="device"/></span><div><h2>数字人视频工具</h2><p>管理本机视频读写、剪辑与输出组件。语音转写、逐字对齐、配音与数字人视频使用云端服务。</p></div><button type="button" className="secondary" onClick={onOpenMediaSettings}>打开制作设置</button></article>
            <article className="panel local-setting-card"><span className="settings-tool-icon"><Icon name="link"/></span><div><h2>AI 工具连接</h2><p>查看 WorkBuddy、Codex 的连接状态，继续配置或处理连接问题。</p></div><button type="button" className="secondary" onClick={onOpenConnection}>管理连接</button></article>
            </div>
          </div>
          </>}
        </div>
        <div hidden={section !== "components"}>
          {section === "components" && <>
            <SetupGuide active={active} blocked={preparationBlocked} onAuthError={onAuthError} onDone={onBack}
              onNavigate={action => {
                if (action === "media") onOpenMediaSettings();
                else if (action === "workbuddy") onOpenConnection();
                else if (action === "publishing" && onOpenPublishing) onOpenPublishing();
                else onSectionChange(action === "directory" ? "storage" : action === "updates" ? "updates" : action === "publishing" ? "connections" : "local");
              }} />
            <details className="setup-advanced" onToggle={event => setAdvancedOpen(event.currentTarget.open)}><summary>高级：逐项组件与路径检查</summary>
              <ComponentCenter active={active && advancedOpen} preparationBlocked={preparationBlocked} onAuthError={onAuthError}
                onWorkDirectory={() => onSectionChange("storage")} onMediaSettings={onOpenMediaSettings}
                onLocalAgent={() => onSectionChange("local")} onWorkBuddy={onOpenConnection} onIntegrations={() => onOpenPublishing ? onOpenPublishing() : onSectionChange("connections")} />
            </details>
          </>}
        </div>
        <div hidden={section !== "storage"}>
          <div className="settings-section-heading"><p>文字、声音、形象、素材和生成的视频都会保存在本机工作目录。</p></div>
          <article className="panel work-directory-card">
            <header><Icon name="device"/><div><h2>本地工作目录</h2><p>目录更换会在下次启动时迁移现有资料，原目录会保留以便回退。</p></div></header>
            {directoryBusy && !workDirectory && <div className="settings-state" role="status">正在读取目录…</div>}
            {workDirectory && <>
              <div className="work-directory-location"><span>当前资料位置</span><strong title={workDirectory.data_dir}>{workDirectory.data_dir}</strong></div>
              {workDirectory.pending_data_dir && <div className="work-directory-location pending"><span>下次启动后</span><strong title={workDirectory.pending_data_dir}>{workDirectory.pending_data_dir}</strong></div>}
              <MigrationFailureNotice failure={workDirectory.migration_failure} />
              <RestartIssues tasks={directoryRestart.tasks} saveIssues={directoryRestart.saveIssues} />
              <div className="settings-field work-directory-picker">
                <label htmlFor="selected-work-directory">选择工作目录</label>
                <div><input id="selected-work-directory" value={directoryDraft} onChange={event => { setDirectoryDraft(event.target.value); setDirectoryNotice(""); }} disabled={directoryBusy || directoryLocked} placeholder="输入或选择本机绝对路径" spellCheck={false} />
                  {window.pywebview?.api.choose_directory && <button type="button" className="secondary" disabled={directoryBusy || directoryLocked} onClick={() => void chooseWorkDirectory()}>浏览…</button>}</div>
                <small>选择新位置后，工作台会建立独立的 SuperIPWorkbenchData 资料文件夹。已有资料目录保持原名；已保存的迁移目标以上方位置为准。运行中的任务继续使用当前目录。</small>
              </div>
              {workDirectory.restriction_reason === "environment_override" && <p className="work-directory-muted">当前后台使用了另一个由 SUPERIP_DATA_DIR 指定的隔离数据目录。请安全退出该后台，清除启动环境中的这项设置，再从桌面快捷方式打开工作台。</p>}
              {workDirectory.restriction_reason === "restricted_service" && <p className="work-directory-muted">当前连接的后台不是桌面受管服务。请安全退出该后台，再从桌面快捷方式打开工作台。</p>}
              {workDirectory.env_override && !workDirectory.restriction_reason && <p className="work-directory-muted">当前进程通过环境变量指定了隔离数据目录，请从正常桌面入口打开工作台后修改。</p>}
              <div className="work-directory-actions">
                {workDirectory.requires_restart && window.pywebview?.api.restart_workbench && <button type="button" className="secondary" disabled={directoryBusy} onClick={() => void restartWorkDirectory(workDirectory)}>立即重启</button>}
                <button type="button" className="primary" disabled={directoryBusy || directoryLocked || !directoryDraft.trim()} onClick={() => void saveWorkDirectory()}>{directoryBusy ? "正在处理…" : "保存工作目录"}</button>
              </div>
            </>}
            {directoryError && <p className="work-directory-message error" role="alert">{directoryError} <button type="button" onClick={() => void loadWorkDirectory()}>重试</button></p>}
            {directoryNotice && <p className="work-directory-message" role="status">{directoryNotice}</p>}
          </article>
        </div>
        {section === "updates" && <p>社区版使用独立的发行渠道，不检查商业版更新。</p>}
      </div>
    </div>
  </section>;
}
