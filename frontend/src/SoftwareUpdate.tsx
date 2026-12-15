import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import "./software-update.css";

type UpdateState = {
  current_version: string;
  current_commit: string | null;
  state: "idle" | "checking" | "available" | "downloading" | "ready" | "installing" | "failed";
  release: null | { version: string; release_notes: string[]; size: number; mandatory: boolean; trial?: boolean };
  downloaded_bytes: number;
  last_checked: string | null;
  error: null | { code: string; message: string };
  install_supported: boolean;
  install_mode?: "normal" | "repair" | "choose" | "unavailable";
  scheduled: boolean;
  skipped_version: string | null;
  last_result: null | { status: string; version: string; message: string };
};

type FeatureState = { enabled: boolean; sequence: number; web_content_id: string | null; phase: string; error: null | { message: string }; restart_required: boolean };

const labels: Record<UpdateState["state"], string> = {
  idle: "暂无新版本", checking: "正在检查…", available: "发现新版本", downloading: "正在下载…",
  ready: "更新已准备好", installing: "正在备份资料并打开升级窗口…", failed: "更新未完成",
};
let checkedThisPage = false;

type Trial = { candidate: string; kind: "full" | "hot"; version: string; sequence: number; notes: string[] };
function useTrial(enabled = true) {
  const [trial, setTrial] = useState<Trial | null>(null);
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    setTrial(null);
    if (!enabled) return;
    let alive = true;
    let sequence = 0;
    const check = async () => {
      const n = ++sequence;
      const value = await api<Trial>("/update/trial").catch(() => null);
      if (alive && sequence === n) setTrial(value?.candidate ? value : null);
    };
    void check();
    const timer = window.setInterval(check, 60000);
    window.addEventListener("focus", check);
    return () => { alive = false; clearInterval(timer); window.removeEventListener("focus", check); };
  }, [enabled, refresh]);
  return { trial: enabled ? trial : null, refreshTrial: () => setRefresh(n => n + 1) };
}

function trialName(trial: Trial) {
  return trial.kind === "full" ? trial.version : `${trial.version} 功能更新 ${trial.sequence}`;
}

export function UpdateNotice({ onOpen, gray }: { onOpen: () => void; gray?: boolean }) {
  const { trial } = useTrial(Boolean(gray));
  const [value, setValue] = useState<UpdateState | null>(null);
  useEffect(() => {
    let alive = true;
    const load = () => void api<UpdateState>("/update/status").then(v => { if (alive) setValue(v); }).catch(() => {});
    load();
    const timer = window.setInterval(load, 15000);
    const startupCheck = window.setTimeout(() => {
      if (checkedThisPage) return;
      checkedThisPage = true;
      void api<UpdateState>("/update/check", { method: "POST", body: "{}" })
        .then(v => { if (alive) setValue(v); })
        .catch(() => {});
    }, 3000);
    return () => { alive = false; clearInterval(timer); clearTimeout(startupCheck); };
  }, []);
  if (trial && !value?.release && !value?.scheduled) return <div className="alert notice" role="status">
    <span>可试用新版 · {trialName(trial)}</span><button type="button" className="secondary" onClick={onOpen}>查看更新</button>
  </div>;
  if (!value?.release || value.skipped_version === value.release.version && !value.release.mandatory) return null;
  if (!["available", "downloading", "ready"].includes(value.state)) return null;
  return <div className="alert notice" role="status"><span>{value.scheduled ? "已预约的更新可安装。" : labels[value.state]} 版本 {value.release.version}{value.release.mandatory ? " · 建议尽快安装" : ""}</span> <button type="button" className="secondary" onClick={onOpen}>查看更新</button></div>;
}

export default function SoftwareUpdate() {
  const confirm = useConfirmDialog();
  const titleId = useId();
  const { trial, refreshTrial } = useTrial();
  const [value, setValue] = useState<UpdateState | null>(null);
  const [features, setFeatures] = useState<FeatureState | null>(null);
  const loadedWebContent = document.querySelector<HTMLMetaElement>('meta[name="superip-web-content-id"]')?.content || null;
  const [directories, setDirectories] = useState<string[]>([]);
  const [optionsAttempt, setOptionsAttempt] = useState(0);
  const [optionsFailed, setOptionsFailed] = useState(false);
  const [selected, setSelected] = useState("");
  const repair = value?.install_mode === "repair" || value?.install_mode === "choose";
  const [pendingAction, setPendingAction] = useState("");
  const [error, setError] = useScopedError();
  const [loadError, setLoadError] = useScopedError();
  const alive = useRef(true);
  const loading = useRef(false);
  const currentValue = useRef(value);
  currentValue.current = value;
  const load = useCallback(async () => {
    if (loading.current) return;
    loading.current = true;
    try {
      const [result, featureState] = await Promise.all([api<UpdateState>("/update/status"),
        api<FeatureState>("/feature-updates/status").catch(() => null)]);
      if (alive.current) {
        setValue(result);
        setFeatures(featureState);
        setLoadError("");
      }
    } catch (reason) {
      if (alive.current) setLoadError(reason instanceof Error ? reason : "暂时无法读取更新状态。");
    } finally {
      loading.current = false;
    }
  }, []);
  useEffect(() => {
    alive.current = true;
    void load();
    const timer = window.setInterval(() => void load(), 2000);
    return () => { alive.current = false; clearInterval(timer); };
  }, [load]);
  useEffect(() => {
    setDirectories([]); setSelected(""); setOptionsFailed(false);
    if (!repair || value?.state !== "ready") return;
    let active = true;
    const refresh = async () => {
      try {
        const options = await api<{directories: string[]}>("/update/install-options");
        if (active) { setDirectories(options.directories); setOptionsFailed(!options.directories.length); }
      } catch {
        if (active) setOptionsFailed(true);
      }
    };
    void refresh();
    return () => { active = false; };
  }, [repair, value?.state, value?.install_mode, value?.release?.version, optionsAttempt]);
  const directory = value?.install_mode === "repair" && directories.length === 1
    ? directories[0] : directories.find(path => path === selected);
  const action = async (name: string) => {
    const installVersion = value?.release?.version;
    if (name === "install") {
      if (!installVersion || value?.state !== "ready" || (repair && !directory)) return;
      if (!await confirm({
        context: "软件更新",
        title: repair ? "修复并升级工作台？" : "升级并重启工作台？",
        summary: directory ? [{ label: "升级到此目录", value: directory }] : undefined,
        message: `即将升级至 ${installVersion}。升级窗口会持续显示进度，完成后自动打开工作台。`,
        details: ["请先保存尚未提交的编辑。", "软件会检查正在运行的任务，并自动退出后台服务。", "升级前会暂时结束工作台连接；外部工具的连接设置会保留。"],
        note: "已保存的资料与设置会保留；无需在任务管理器中关闭进程。",
        cancelLabel: "稍后升级", confirmLabel: "升级并重启",
      }) || !alive.current) return;
      const latest = currentValue.current;
      if (latest?.state !== "ready" || latest.release?.version !== installVersion || latest.install_mode !== value.install_mode || !latest.install_supported) {
        setError("更新状态已变化，请重新检查后再安装。");
        return;
      }
    }
    setPendingAction(name); setError("");
    try {
      if (name === "check") refreshTrial();
      if (name === "check") void api<FeatureState>("/feature-updates/check", { method: "POST", body: "{}" }).catch(() => {});
      if (name === "install" && window.pywebview?.api.install_update && installVersion) {
        if (directory) await window.pywebview.api.install_update(installVersion, directory);
        else await window.pywebview.api.install_update(installVersion);
      } else {
        if (name === "install") throw new Error("请在原生工作台窗口中安装更新。");
        const body = name === "schedule" ? { confirm: true, version: value?.release?.version } : {};
        const result = await api<UpdateState>(`/update/${name}`, { method: "POST", body: JSON.stringify(body) });
        if (alive.current) {
          setValue(result);
          setLoadError("");
        }
      }
    } catch (reason) {
      if (alive.current) {
        setError(reason instanceof Error ? reason.message : String(reason || "更新未完成，请重试。"));
        if (repair && name === "install") setOptionsAttempt(n => n + 1);
      }
    } finally { if (alive.current) setPendingAction(""); }
  };
  async function acceptTrial() {
    if (!trial || pendingAction || !await confirm({
      title: "试用新版？",
      message: trial.kind === "hot" ? "将采用试用版功能，当前窗口不会自动刷新。" : "将下载试用版，安装时仍需你确认。",
      note: "试用版可能不稳定。同一安装目录下的其他账号也会使用该版本，退出灰度不会自动降级。",
      confirmLabel: "确认试用", cancelLabel: "暂不试用"
    }) || !alive.current) return;
    setPendingAction("trial"); setError("");
    try {
      await api("/update/trial", { method: "POST", body: JSON.stringify({ candidate: trial.candidate, confirm: true }) });
    } catch (reason) {
      if (alive.current) setError(reason instanceof Error ? reason : "请重新检查试用资格。");
    } finally {
      if (alive.current) { setPendingAction(""); refreshTrial(); void load(); }
    }
  }
  const busy = Boolean(pendingAction);
  const installing = pendingAction === "install" || value?.state === "installing";
  // A service restart is expected after the native installation has been confirmed.
  const visibleLoadError = installing ? "" : loadError;
  const progress = value?.release && value.release.size > 0
    ? Math.max(0, Math.min(100, Math.floor(100 * value.downloaded_bytes / value.release.size))) : 0;
  const preparing = value?.state === "downloading" && value.downloaded_bytes === 0;
  const checkedAt = value?.last_checked ? new Date(value.last_checked) : null;
  const checkedTime = checkedAt && !Number.isNaN(checkedAt.getTime())
    ? checkedAt.toLocaleString("zh-CN", { hour12: false }) : "";
  const status = installing ? labels.installing
    : pendingAction === "check" ? labels.checking
    : visibleLoadError ? "更新状态暂不可用"
    : preparing ? "正在准备更新文件…"
    : value?.state === "downloading" && progress === 100 ? "正在校验更新文件…"
    : value ? value.last_checked || value.state !== "idle" ? labels[value.state] : "尚未检查更新"
    : "正在读取更新状态…";
  return <article className="software-update" aria-labelledby={titleId}>
    <div className="software-update-header">
      <div className="software-update-summary">
        <div className="software-update-heading"><h2 className="software-update-title" id={titleId}>软件更新</h2>{value && <span className="software-update-version">当前版本 {value.current_version}</span>}</div>
        <p className="software-update-status" data-state={visibleLoadError ? "failed" : value?.state || "loading"} role="status">{value?.release?.trial ? "灰度试用 · " : ""}{status}{value?.release ? ` · ${value.release.version}` : ""}</p>
        {checkedTime && <p className="software-update-checked">最近检查：<time dateTime={value!.last_checked!}>{checkedTime}</time></p>}
      </div>
      <div className="software-update-actions">
        {value?.release && ["available", "failed"].includes(value.state) && <button type="button" className="primary" disabled={busy} onClick={() => void action("download")}>{pendingAction === "download" ? "正在准备下载…" : "下载更新"}</button>}
        {value?.state === "ready" && <><button type="button" className="primary" disabled={busy || !value.install_supported || (repair && !directory) || !window.pywebview} onClick={() => void action("install")}>{installing ? "正在准备安装…" : repair ? "修复并升级" : "立即升级"}</button>{!value.release?.trial && <button type="button" className="secondary" disabled={busy || !value.install_supported} onClick={() => void action("schedule")}>下次打开时提醒</button>}</>}
        <button type="button" className="secondary" disabled={busy || ["checking", "downloading", "installing"].includes(value?.state || "")} onClick={() => void action("check")}>{pendingAction === "check" || value?.state === "checking" ? "正在检查…" : "检查更新"}</button>
        {(value?.state === "downloading" || value?.scheduled) && <button type="button" className="secondary" disabled={busy} onClick={() => void action("cancel")}>取消</button>}
        {value?.release && !value.release.mandatory && ["available", "ready"].includes(value.state) && <button type="button" className="text-button" disabled={busy} onClick={() => void action("skip")}>跳过此版本</button>}
      </div>
    </div>
    {trial && value && !value.release?.trial && !value.release?.mandatory && !value.scheduled && <section className="software-update-notes">
      <h3>灰度试用 · {trialName(trial)}</h3>
      {trial.notes.length > 0 && <ul>{trial.notes.map((note, i) => <li key={i}>{note}</li>)}</ul>}
      <button type="button" className="secondary" disabled={busy || ["checking","downloading","installing"].includes(value.state)}
        onClick={() => void acceptTrial()}>{pendingAction === "trial" ? "正在准备试用…" : "试用新版"}</button>
    </section>}
    {repair && value?.state === "ready" && <div className="software-update-hint">
      {value.install_mode === "choose" ? <label>发现多个工作台副本，请选择升级目录
        <select value={directory || ""} onChange={event => setSelected(event.target.value)} disabled={busy}>
          <option value="">请选择目录</option>
          {directories.map((path, index) => <option key={path} value={path}>{index === 0 ? "当前使用" : "原安装位置"} · {path}</option>)}
        </select></label> : <p>工作台安装位置已变更。{directory && <>新版将安装到 <strong>{directory}</strong>。</>}</p>}
      {optionsFailed ? <p>暂时无法读取安装位置。<button type="button" className="text-button" onClick={() => setOptionsAttempt(n => n + 1)}>重新读取</button></p> : <p>{directories.length ? "将使用已下载的安装包，保留当前资料和设置。" : "正在读取可用安装目录…"}</p>}
    </div>}
    {value?.state === "downloading" && <div className="software-update-progress"><progress aria-label="更新文件进度" max={100} value={preparing ? undefined : progress}/>{!preparing && <p>{progress}% · 已准备 {(value.downloaded_bytes / 1024 / 1024).toFixed(1)} MB{value.release ? ` / ${(value.release.size / 1024 / 1024).toFixed(1)} MB` : ""}</p>}</div>}
    {installing && <p className="software-update-hint" role="status" aria-live="polite">正在准备升级。独立升级窗口打开后，工作台才会关闭；请稍候。</p>}
    {features?.enabled && <div className="software-update-notes" aria-label="功能内容更新"><h3>功能内容更新</h3>
      <p>{features.sequence ? `已准备第 ${features.sequence} 次功能更新。` : "当前使用安装包内置功能。"} 页面与文案规则会在后台准备，校验完成后可用，无需重新安装。</p>
      {features.web_content_id && features.web_content_id !== loadedWebContent ? <p>新页面可在下次打开工作台时使用；正在执行的任务继续原版本。<button type="button" className="text-button" disabled={installing} onClick={async () => {
        if (await confirm({ context: "功能内容更新", title: "重新载入页面？", message: "请先保存尚未提交的编辑。已保存的内容和后台任务会保留。", confirmLabel: "重新载入", cancelLabel: "稍后使用" })) window.location.reload();
      }}>现在使用新页面</button></p> : <p>当前页面已就绪，新的文案任务使用已准备的规则。</p>}
      {features.error && <p className="software-update-hint">暂时无法完成本次检查，当前可用功能会保留。</p>}
    </div>}
    {value?.release && value.release.release_notes.length > 0 && <div className="software-update-notes"><h3>更新内容</h3><ul>{value.release.release_notes.map((note, index) => <li key={index}>{note}</li>)}</ul></div>}
    <p className="software-update-history"><a href="/changelog.html" target="_blank" rel="noreferrer">查看全部版本的更新记录</a></p>
    {value?.scheduled && <p className="software-update-hint">已预约下次打开工作台时提醒安装；不会自动关闭未保存的编辑。</p>}
    {value && !value.install_supported && <p className="software-update-hint">当前为开发版或便携版；自动安装需使用正式安装版。</p>}
    {visibleLoadError && <div className="software-update-error" role="alert"><p>{visibleLoadError} 将自动重试。</p><button type="button" className="text-button" onClick={() => void load()}>重试读取</button></div>}
    {(error || value?.error) && <p className="software-update-error" role="alert">{error || value?.error?.message}</p>}
    {value?.last_result && <p className="software-update-hint">上次升级记录 · {value.last_result.version}：{value.last_result.message}</p>}
    {value?.current_commit && <details className="software-update-details"><summary>版本详情</summary><dl><dt>当前版本</dt><dd>{value.current_version}</dd><dt>构建提交</dt><dd><code>{value.current_commit}</code></dd></dl></details>}
  </article>;
}
