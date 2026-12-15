import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type MediaConfig } from "./api";
import "./media-library.css";
import { useConfirmDialog } from "./ConfirmDialog";
import AsrSetup from "./AsrSetup";
import AsyncTaskNotice from "./AsyncTaskNotice";
import DependencySourceSettings, { defaultDependencySources } from './DependencySourceSettings';

type RuntimeKey = Exclude<keyof MediaConfig, "execution" | "dependency_sources">;
const fields: [RuntimeKey, string][] = [
  ["skill_root", "数字人组件目录"], ["python_executable", "数字人 Python 程序"],
  ["dh_engine_root", "数字人引擎目录"],
  ["ffmpeg", "FFmpeg 程序"], ["ffprobe", "FFprobe 程序"],
];
const fieldGroups: { title: string; description: string; keys: RuntimeKey[] }[] = [
  { title: "人物与口型", description: "让人物画面跟随配音说话。", keys: ["skill_root", "python_executable", "dh_engine_root"] },
  { title: "字幕与视频输出", description: "对齐字幕并合成视频；FFmpeg 与 FFprobe 可使用系统已有命令。", keys: ["ffmpeg", "ffprobe"] },
];
export interface MediaDeviceSettingsProps { onAuthError: (error: unknown) => void; onBack: () => void; active?: boolean; focus?: "production" | "asr"; onWorkDirectory?: () => void; onRuntimeConfigDirty?: (dirty: boolean) => void; onComponents?: () => void }

export default function MediaDeviceSettings({ onAuthError, onBack, active = true, focus = "production", onWorkDirectory, onRuntimeConfigDirty, onComponents }: MediaDeviceSettingsProps) {
  const confirm = useConfirmDialog(active);
  const [config, setConfig] = useState<MediaConfig | null>(null);
  const [saved, setSaved] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [retry, setRetry] = useState(0);
  const dirty = config !== null && JSON.stringify(config) !== saved;
  const dirtyCallback = useRef(onRuntimeConfigDirty);
  dirtyCallback.current = onRuntimeConfigDirty;
  useEffect(() => { onRuntimeConfigDirty?.(dirty); }, [dirty, onRuntimeConfigDirty]);
  useEffect(() => () => { dirtyCallback.current?.(false); }, []);
  useEffect(() => {
    if (!active || dirty) return;
    let live = true;
    setError("");
    api<{ config: MediaConfig }>("/media/config").then(result => {
      if (live) { setConfig(result.config); setSaved(JSON.stringify(result.config)); }
    }).catch(reason => {
      if (!live) return;
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "设备配置读取失败。");
    });
    return () => { live = false; };
  }, [active, dirty, onAuthError, retry]);
  async function save() {
    if (!config) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const latest = await api<{ config: MediaConfig }>("/media/config");
      const merged = { ...latest.config };
      const baseline = JSON.parse(saved) as MediaConfig;
      // Only apply runtime fields changed here; defaults may have changed in the library.
      for (const [key] of fields) if (config[key] !== baseline[key]) merged[key] = config[key];
      if (JSON.stringify(config.dependency_sources) !== JSON.stringify(baseline.dependency_sources)) {
        const prior = { ...defaultDependencySources, ...baseline.dependency_sources };
        const edits = { ...defaultDependencySources, ...config.dependency_sources };
        const sources = { ...defaultDependencySources, ...latest.config.dependency_sources };
        for (const key of Object.keys(edits) as (keyof typeof edits)[]) if (edits[key] !== prior[key]) sources[key] = edits[key];
        merged.dependency_sources = sources;
      }
      const result = await api<{ config: MediaConfig }>("/media/config", { method: "PUT", body: JSON.stringify(merged) });
      setConfig(result.config); setSaved(JSON.stringify(result.config));
      window.dispatchEvent(new Event("media-config-changed"));
      setNotice("设备配置已保存。");
    } catch (reason) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
      else setError(reason instanceof Error ? reason : "保存失败，请重试。");
    } finally { setBusy(false); }
  }
  async function back() {
    if (busy) return;
    if (dirty && !await confirm({
      title: "放弃设备设置修改？",
      message: "本次尚未保存的路径和运行环境修改会丢失，已保存的设备配置会保留。",
      confirmLabel: "放弃修改", cancelLabel: "继续编辑", tone: "danger",
    })) return;
    if (dirty) { setConfig(JSON.parse(saved) as MediaConfig); setNotice(""); setError(""); }
    onBack();
  }
  const visibleGroups = focus === "production" ? fieldGroups : [];
  return <section className="md-settings" aria-labelledby="md-title">
    <button type="button" className="text-button" disabled={busy} onClick={() => void back()}>{focus === "asr" ? "← 返回对标视频写稿" : "← 返回工作台"}</button>
    <header><h1 id="md-title">{focus === "asr" ? "语音转写服务" : "视频制作设置"}</h1><p>{focus === "asr" ? "语音转写与逐字对齐使用云端服务，处理前确认本次费用；无需安装本机语音模型。历史记录和已生成结果仍可查看。" : "语音处理、配音与数字人视频使用你配置的服务，第三方服务可能收费。本机保留视频读写、剪辑与输出组件。"}</p></header>
    {onComponents && <section className="md-status"><div><h2>组件与依赖</h2><p>统一查看本机视频读写、剪辑与输出工具的安装状态。</p>{dirty && <p>先保存当前修改，再进入组件中心。</p>}</div><button type="button" className="secondary" disabled={busy || dirty} onClick={onComponents}>打开组件与依赖</button></section>}
    <AsyncTaskNotice active={Boolean(error || notice)} label={error ? "设备或语音服务状态未更新" : "设备设置状态"}><p>{error || notice}</p><button type="button" className="secondary" onClick={() => setRetry(value => value + 1)}>重新读取配置</button></AsyncTaskNotice>
    {!config && !error && <p role="status">正在读取设备配置…</p>}
    {config && <>
      {dirty && <p className="footnote">先保存下面修改的配置，再准备或重新检查组件。自动准备不会覆盖未保存的修改。</p>}
      {focus === "asr" && <AsrSetup active={active && !busy} preparationBlocked={dirty} refreshKey={saved} onAuthError={onAuthError} onWorkDirectory={onWorkDirectory} onReady={() => setRetry(value => value + 1)} />}
      {visibleGroups.length > 0 && <details className="md-advanced"><summary>高级设备配置</summary><p>供已有环境维护时使用。云端语音无需填写模型路径；保存配置不会安装或下载组件。</p>
        <form onSubmit={event => { event.preventDefault(); void save(); }}><fieldset disabled={busy}>
          {visibleGroups.map(group => <section className="md-field-group" key={group.title}><h3>{group.title}</h3><p>{group.description}</p><div className="md-field-grid">{fields.filter(([key]) => group.keys.includes(key)).map(([key, label]) => <div className="md-field" key={key}><label htmlFor={`md-${key}`} >{label}</label><input id={`md-${key}`} value={config[key] || ""} onChange={event => { setConfig({ ...config, [key]: event.target.value }); setNotice(""); }}/></div>)}</div></section>)}
          <DependencySourceSettings value={config.dependency_sources} onChange={value => { setConfig({ ...config, dependency_sources: value }); setNotice(''); }} />
          <div className="md-save-row"><button type="submit" className="primary" disabled={!dirty}>{busy ? "正在保存…" : "保存设备配置"}</button><span>{dirty ? "有未保存的修改" : "修改后保存，再重新检查制作环境。"}</span></div>
        </fieldset></form>
      </details>}
    </>}
  </section>;
}
