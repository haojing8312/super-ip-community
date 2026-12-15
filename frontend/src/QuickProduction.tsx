import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { formatPoints } from "./points";
import MediaPreview, { AudioPreview } from "./MediaPreview";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudPointsChanged, definitiveCloudRejection } from "./cloud-media-api";
import { CloudFeedback, ExecutionStatus, useCloudProduction } from "./production/CloudProduction";
import useMediaExecution from "./useMediaExecution";
import { selectedCloudSpeechModel } from "./CloudSpeechModelSelect";
import { speechConflicts, speechTextLength } from "./speech-controls";
import { jobNames, jobStatuses, productionApi, productionFile, type ProductionContext, type ProductionStep } from "./production-api";
import { stableSignature } from "./production/types";
import { canonicalPresetOptions, quickProductionApi, runStatusNames, type CreateProductionRun, type PresetOptions, type ProductionPreset, type ProductionRun } from "./quick-production-api";
import "./quick-production.css";
import { ProductionTaskFeedback } from "./production/common";
import { FileDownloadLink, FileLocationButton } from "./LocalFileActions";
import AsyncTaskNotice from "./AsyncTaskNotice";

export type QuickProductionProps = {
  initialRunId?: string;
  userId: string; projectId: string; active: boolean; visible?: boolean; context: ProductionContext; currentOptions: PresetOptions; disabled?: boolean;
  onApplyPreset: (options: PresetOptions) => boolean | Promise<boolean>;
  onConfigureOptions?: (options: PresetOptions) => boolean | Promise<boolean>;
  onRunChange: (run: ProductionRun | null) => void;
  onRefresh: () => Promise<void>; onAuthError: (error: unknown) => void;
  onOpenSettings: () => void; onManual: (step?: ProductionStep) => void;
};
type QuickDraft = { presetId: string; name: string; subtitlesEnabled?: boolean; pendingRun?: CreateProductionRun;
  pendingPreset?: { request_id: string; name: string; options: PresetOptions } };
function validDraft(value: unknown): value is QuickDraft {
  if (!value || typeof value !== "object") return false;
  const item = value as QuickDraft;
  const pending = item.pendingRun;
  return typeof item.presetId === "string" && typeof item.name === "string" && (item.subtitlesEnabled === undefined || typeof item.subtitlesEnabled === "boolean") && (!pending ||
    typeof pending.request_id === "string" && typeof pending.project_id === "string" && typeof pending.preset_id === "string" &&
    Number.isInteger(pending.preset_version) && Number.isInteger(pending.expected_creation_version) && ["local", "cloud"].includes(pending.execution)) &&
    (!item.pendingPreset || typeof item.pendingPreset.request_id === "string" && typeof item.pendingPreset.name === "string" && Boolean(item.pendingPreset.options));
}
const activeRun = (run: ProductionRun) => ["running", "paused", "waiting_confirmation", "interrupted"].includes(run.status);
const message = (value: unknown) => value instanceof Error ? value.message : "操作未完成，请重试。";
const stepNames: Record<string, string> = { pending: "待开始", submitting: "正在确认原提交", queued: "排队中", running: "处理中", succeeded: "已完成", completed: "已完成", skipped: "已跳过", failed: "失败", waiting_confirmation: "等待继续", interrupted: "已中断", cancelled: "已取消", reconciliation_required: "待核对" };
const pauseReasons: Record<string, string> = { auth_required: "账号会话需要恢复后继续。", user_paused: "已暂停后续制作。", service_restart: "服务重启后暂停，请继续原制作任务。", submission_unknown: "上一步提交结果还未确认，继续时会先检查已有任务。", reconciliation_required: "请在原服务中核对任务后继续。", cloud_result_pending: "正在查找已有任务和结果，继续时不会重复生成。" };

/** A keyed workspace prevents account/project switches from accepting late responses. */
export default function QuickProduction(props: QuickProductionProps) {
  return <QuickWorkspace key={`${props.userId}:${props.projectId}`} {...props} />;
}
function QuickWorkspace(props: QuickProductionProps) {
  const { context, currentOptions, projectId, userId, active } = props;
  const draft = useLocalDraft<QuickDraft>({ userId, kind: `quick-production:${projectId}`, initialValue: () => ({ presetId: "", name: "" }), validate: validDraft });
  const effectiveOptions = canonicalPresetOptions({ ...currentOptions, subtitles: { ...currentOptions.subtitles, enabled: draft.value.subtitlesEnabled ?? currentOptions.subtitles.enabled } });
  const optionsRef = useRef(effectiveOptions); optionsRef.current = effectiveOptions;
  const current = useRef(props); current.current = props;
  const draftRef = useRef(draft); draftRef.current = draft;
  const alive = useRef(true), authStopped = useRef(false), locked = useRef(false);
  const [presets, setPresets] = useState<ProductionPreset[]>([]);
  const [runs, setRuns] = useState<ProductionRun[]>([]);
  const [selectedRunId, setSelectedRunId] = useState("");
  useEffect(() => { if (props.initialRunId) setSelectedRunId(props.initialRunId); }, [props.initialRunId]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const [loaded, setLoaded] = useState(false);
  const [readError, setReadError] = useScopedError();
  const [previewId, setPreviewId] = useState("");
  const sequence = useRef(0);
  const interactive = active && props.visible !== false;
  const confirm = useConfirmDialog(interactive);
  const mode = useMediaExecution(active, props.onAuthError);
  const currentRuns = runs.filter(item => item.creation.id === context.creation?.id && item.creation.revision === context.creation?.revision);
  const outstanding = runs.find(activeRun);
  const recoverableRuns = runs.filter(item => ["cancelled", "stale"].includes(item.status) && item.recovery_available === true);
  const visibleRuns = [...new Map([...(outstanding ? [outstanding] : []), ...recoverableRuns, ...currentRuns].map(item => [item.id, item])).values()];
  const run = visibleRuns.find(item => item.id === selectedRunId) || outstanding || recoverableRuns[0] || currentRuns[0] || null;
  const unresolvedJobs = context.unresolved_cloud_jobs || [];
  const runIsCurrent = Boolean(run && run.creation.id === context.creation?.id && run.creation.revision === context.creation?.revision && context.creation.approved);
  const cloud = useCloudProduction(interactive && (mode.execution === "cloud" || run?.execution === "cloud"), props.onAuthError);
  const preset = presets.find(item => item.id === draft.value.presetId && !item.archived);
  const sameOptions = Boolean(preset && stableSignature(canonicalPresetOptions(preset.options)) === stableSignature(effectiveOptions));
  const disabled = Boolean(props.disabled || busy || cloud.busy || authStopped.current || !interactive || ["conflict", "error"].includes(draft.status.state));
  const pending = draft.value.pendingRun;
  const speechModel = selectedCloudSpeechModel(cloud.context, preset?.options.narration.model_code || "provider-default");
  const speechTextLimit = speechModel.speech.max_text_length || 5000;
  const speechTextCount = speechTextLength(context.creation?.body || "");
  const speechTextTooLong = mode.execution === "cloud" && speechTextCount > speechTextLimit;
  const voiceReady = speechModel.enabled && (!speechModel.requires_voice_clone || cloud.context?.voices.some(item => item.voice_asset_id === preset?.options.narration.voice_id && item.status === "ready"))
    && (!preset || speechConflicts(speechModel.speech, preset.options.narration, context.creation?.body || "").length === 0);
  const jobs = context.jobs.filter(job => job.creation_id === context.creation?.id && job.revision === context.creation?.revision);
  const products = jobs.filter(job => job.status === "succeeded" && !job.stale && ["narration", "avatar", "edit", "cover"].includes(job.kind));
  const preview = products.find(job => job.id === previewId);
  useEffect(() => { alive.current = true; return () => { alive.current = false; ++sequence.current; }; }, []);
  const fail = useCallback((failure: unknown) => {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) { authStopped.current = true; current.current.onAuthError(failure); }
    else setError(failure);
  }, []);
  const refresh = useCallback(async () => {
    const ticket = ++sequence.current;
    const [saved, history] = await Promise.all([quickProductionApi.presets(), quickProductionApi.runs(projectId)]);
    if (!alive.current || ticket !== sequence.current) return;
    setPresets(saved.items);
    const ordered = [...history.items].filter(item => item.project_id === projectId && item.schema_version !== 2).sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
    setRuns(ordered); setLoaded(true); setReadError("");
    const original = draftRef.current.value.pendingRun;
    const recovered = original && ordered.find(item => item.request_id === original.request_id);
    if (recovered) {
      if (draftRef.current.update(previous => ({ ...previous, pendingRun: undefined }))) {
        setSelectedRunId(recovered.id); setNotice("已找到原制作任务，继续跟踪同一条记录。");
      }
    }
  }, [projectId]);
  useEffect(() => {
    if (!active || authStopped.current) return;
    let cancelled = false; let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try { await refresh(); }
      catch (failure) { if (!cancelled && alive.current) { setReadError(failure); if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure); } }
      if (!cancelled && !authStopped.current) timer = setTimeout(() => void poll(), 3000);
    }
    void poll(); return () => { cancelled = true; clearTimeout(timer); ++sequence.current; };
  }, [active, refresh, fail]);
  const notifiedRun = outstanding || run;
  const runSignature = notifiedRun ? `${notifiedRun.id}:${notifiedRun.version}:${notifiedRun.status}:${notifiedRun.recovery_available === true}` : "";
  useEffect(() => { if (active) current.current.onRunChange(notifiedRun); }, [runSignature, active]);
  function persist(next: QuickDraft | ((previous: QuickDraft) => QuickDraft)) {
    if (!draftRef.current.update(next)) throw new Error("快捷制作记录未能保存，请先处理本机草稿问题，当前内容仍保留。");
  }
  async function execute(label: string, action: () => Promise<void>) {
    if (locked.current || disabled) return;
    locked.current = true; setBusy(label); setError(""); setNotice("");
    try { await action(); } catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function acceptRun(value: ProductionRun) {
    if (!alive.current) return;
    setSelectedRunId(value.id); setRuns(previous => [value, ...previous.filter(item => item.id !== value.id)]);
    current.current.onRunChange(activeRun(value) ? value : runs.find(item => item.id !== value.id && activeRun(item)) || value);
    await current.current.onRefresh();
    if (alive.current) await refresh();
  }
  function applyPreset() { if (preset) void execute("apply", async () => {
    if (!await current.current.onApplyPreset(structuredClone(preset.options))) return;
    if (!alive.current) return;
    persist(previous => ({ ...previous, subtitlesEnabled: preset.options.subtitles.enabled }));
    if (alive.current) setNotice(`已应用「${preset.name}」v${preset.version}，当前稿件保持不变。`);
  }); }
  function configure(options: PresetOptions) { void execute("configure", async () => {
    const accepted = await (current.current.onConfigureOptions || current.current.onApplyPreset)(options);
    if (!accepted || !alive.current) return;
    persist(previous => ({ ...previous, subtitlesEnabled: options.subtitles.enabled }));
  }); }
  function savePreset(update: boolean) { void execute("preset", async () => {
    const name = draftRef.current.value.name.trim();
    if (!name) throw new Error("请先填写预设名称。");
    if (update && preset && !await confirm({ title: "更新这份制作预设？", message: `将以当前设置更新「${preset.name}」。已开始的任务继续使用原设置。`, confirmLabel: "更新预设", cancelLabel: "保留原预设" })) return;
    let result: { preset: ProductionPreset };
    if (update && preset) result = await quickProductionApi.updatePreset(preset.id, { expected_version: preset.version, name, options: structuredClone(optionsRef.current) });
    else {
      const previous = draftRef.current.value.pendingPreset;
      const signature = stableSignature({ name, options: optionsRef.current });
      const value = previous && stableSignature({ name: previous.name, options: previous.options }) === signature ? previous : { request_id: crypto.randomUUID(), name, options: structuredClone(optionsRef.current) };
      persist(old => ({ ...old, pendingPreset: value }));
      result = await quickProductionApi.createPreset(value);
    }
    if (!alive.current) return;
    persist(old => ({ ...old, presetId: result.preset.id, name: result.preset.name, pendingPreset: undefined }));
    await refresh(); setNotice(update ? "预设已更新，已开始的任务仍使用原设置。" : "当前设置已保存为制作预设。");
  }); }
  function archivePreset() { if (preset) void execute("archive", async () => {
    if (!await confirm({ title: "归档这份预设？", message: `「${preset.name}」将从可选列表移除，已有任务和结果保留。`, confirmLabel: "归档预设", cancelLabel: "保留" })) return;
    await quickProductionApi.archivePreset(preset.id, preset.version);
    if (!alive.current) return;
    persist(previous => ({ ...previous, presetId: "" })); await refresh();
  }); }
  function start(recover = false) { void execute("start", async () => {
    let value = draftRef.current.value.pendingRun;
    if (!recover) {
      if (!preset || !sameOptions || !context.creation?.approved || outstanding || !mode.ready) throw new Error("请先应用可用预设并确认当前稿件。");
      if (value) throw new Error("原制作任务尚未确认，请先恢复原提交。");
      value = { request_id: crypto.randomUUID(), project_id: projectId, preset_id: preset.id, preset_version: preset.version, expected_creation_version: context.creation.version, execution: mode.execution, fee_policy: "automatic" };
      persist(previous => ({ ...previous, pendingRun: value }));
    }
    if (!value || value.project_id !== projectId) throw new Error("无法恢复这条提交，请重新读取任务记录。");
    let result: { run: ProductionRun };
    try { result = await quickProductionApi.createRun(value); }
    catch (failure) { if (alive.current && definitiveCloudRejection(failure)) persist(previous => ({ ...previous, pendingRun: undefined })); throw failure; }
    if (!alive.current) return;
    persist(previous => ({ ...previous, pendingRun: undefined }));
    await acceptRun(result.run);
  }); }
  function control(action: "pause" | "resume" | "retry" | "cancel") { if (run) void execute(action, async () => {
    if (action === "retry" && run.fee_policy !== "automatic" && !await confirm({ title: "继续未完成的阶段？", message: "已完成的结果会保留。重新生成将再次确认。", confirmLabel: "继续制作", cancelLabel: "暂不继续" })) return;
    if (action === "cancel" && !await confirm({ title: "结束此制作流程？", message: "只停止后续步骤，已经提交的云端任务仍会继续并可能计费；已完成结果保留。", details: ["原生成任务完成或管理员核对结束后，才能用其他预设新建制作。"], confirmLabel: "结束此流程", cancelLabel: "保留流程" })) return;
    const result = await quickProductionApi.control(run.id, action, run.version); await acceptRun(result.run);
  }); }
  function recoverEndedRun(value: ProductionRun) { void execute("recover-result", async () => {
    const result = await quickProductionApi.control(value.id, "resume", value.version); await acceptRun(result.run);
  }); }
  function recoverManualJob(jobId: string) { void execute("recover-job", async () => {
    await productionApi.recover(jobId);
    if (!alive.current) return;
    await current.current.onRefresh();
    if (alive.current) { await refresh(); setNotice("已找到之前的任务，将继续使用已有结果。"); }
  }); }
  async function approve() {
    if (!run || !runIsCurrent || disabled || pending || locked.current) return;
    await execute("continue-automatically", async () => {
      const result = await quickProductionApi.continueAutomatically(run.id, run.version);
      cloudPointsChanged(); await acceptRun(result.run);
    });
  }
  const localPresetConflict = mode.execution === "local" && Boolean(preset?.options.narration.model_code && preset.options.narration.model_code !== "provider-default");
  const readyToStart = loaded && !readError && !localPresetConflict && context.creation?.approved && preset?.available && sameOptions && !outstanding && !recoverableRuns.length && !unresolvedJobs.length && !pending && mode.ready &&
    (mode.execution !== "cloud" || voiceReady && !cloud.uncertain);
  return <section className="quick-production" aria-label="一键成片" data-project-id={projectId}>
    <header className="qp-heading"><div><span className="qp-eyebrow">固定模板 · 单形象口播</span><h2>一键成片</h2><p>保存一套常用制作设置，从已确认稿件继续生成配音、数字人、字幕与封面。</p></div><button type="button" className="pd-secondary" onClick={() => props.onManual()}>逐步调整</button></header>
    <p className="qp-cost-note">将按所选服务连续制作。使用超级 IP API 时会按各步报价消耗资源站积分，其他服务也可能收费。</p>
    <AsyncTaskNotice label="快捷制作需要处理" scopeKey={`${userId}:${projectId}`} active={interactive && Boolean(localPresetConflict || error || readError || notice || ["conflict", "error"].includes(draft.status.state) || pending || recoverableRuns.length || unresolvedJobs.length)}>
    {localPresetConflict && <p className="qp-alert warning" role="status">该预设使用云端声音模型，请切换云端生成或选择本机预设。<button type="button" disabled={disabled} onClick={props.onOpenSettings}>打开制作设置</button></p>}
    {(error || readError) && <div role="alert" className="qp-alert error">{error || `暂时无法更新记录：${readError}`}<button type="button" disabled={Boolean(busy)} onClick={() => { setError(""); void refresh().catch(fail); }}>重新读取</button></div>}
    {notice && <p className="qp-alert" role="status">{notice}</p>}
    {["conflict", "error"].includes(draft.status.state) && <div className="qp-alert error" role="alert">{draft.status.message}<button type="button" onClick={() => void confirm({ title: "重新读取快捷制作记录？", message: "当前预设名称等未保存输入会被本机记录替换。", confirmLabel: "重新读取", cancelLabel: "保留输入" }).then(ok => { if (ok) draft.reload(); })}>重新读取本机记录</button></div>}
    {pending && <div className="qp-alert warning" role="alert">原制作任务提交尚未确认，已暂停新建。<button type="button" disabled={disabled} onClick={() => start(true)}>恢复原制作提交</button></div>}
    {recoverableRuns.length > 0 && <section className="qp-alert warning" aria-label="已结束流程的云端结果恢复"><strong>有已结束流程的云端结果待恢复</strong><p>继续核对原结果后才能新建；恢复不会重开流程、生成下一阶段或确认新费用。</p>{recoverableRuns.map(item => <div className="qp-actions" key={item.id}><span>{item.creation.title} · 稿件第 {item.creation.revision} 版 · {item.status === "waiting_confirmation" && item.fee_policy === "automatic" ? "准备生成" : runStatusNames[item.status]}</span><button type="button" disabled={disabled} onClick={() => recoverEndedRun(item)}>核对并恢复原结果</button></div>)}</section>}
    {unresolvedJobs.length > 0 && <section className="qp-alert warning" aria-label="本内容云端任务恢复"><strong>本内容有云端任务需要核对</strong><p>此前提交的任务（包括旧稿件）还需要确认结果。请先恢复已有任务，避免重复生成。</p>{unresolvedJobs.map(job => <div className="qp-actions" key={job.id}><span>{jobNames[job.kind]} · 稿件第 {job.revision} 版{job.error?.message ? ` · ${job.error.message}` : ""}</span><button type="button" disabled={disabled} onClick={() => recoverManualJob(job.id)}>核对并恢复原任务</button></div>)}</section>}
    </AsyncTaskNotice>
    <div className="qp-setup-grid">
      <section className="qp-card"><div className="qp-card-title"><h3>制作预设</h3><span>跨稿件复用</span></div>
        <label className="qp-field"><span>选择制作预设</span><select value={draft.value.presetId} disabled={disabled || Boolean(pending)} onChange={event => { const value = presets.find(item => item.id === event.target.value); draft.update(previous => ({ ...previous, presetId: event.target.value, name: value?.name || previous.name })); }}><option value="">{loaded ? "选择已保存的预设" : "正在读取预设…"}</option>{presets.filter(item => !item.archived).map(item => <option value={item.id} key={item.id}>{item.name} · v{item.version}{item.available ? "" : " · 需修复素材"}</option>)}</select></label>
        {preset && <><div className="qp-summary"><span>声音 <strong>{preset.asset_refs.voice?.name || "未选"}</strong></span><span>形象 <strong>{preset.asset_refs.avatar?.name || "未选"}</strong></span><span>字幕 <strong>{preset.options.subtitles.enabled ? "自动生成" : "不添加"}</strong></span><span>封面 <strong>{preset.options.cover.width} × {preset.options.cover.height}</strong></span></div>{preset.issues?.length > 0 && <ul className="qp-issues">{preset.issues.map((issue, index) => <li key={`${issue.field}:${index}`}>{issue.message}</li>)}</ul>}<div className="qp-actions"><button type="button" className="pd-primary" disabled={disabled || !preset.available || Boolean(pending) || Boolean(outstanding)} onClick={applyPreset}>{sameOptions ? "重新应用预设" : "应用这份预设"}</button>{!sameOptions && <span className="qp-muted">选中后需应用，当前设置仍保留</span>}</div></>}
        <details className="qp-save" open={!presets.some(item => !item.archived) || undefined}><summary>配置并保存制作预设</summary>
          <div className="qp-config-grid"><label className="qp-field"><span>预设声音</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.narration.voice_id} onChange={event => configure({ ...effectiveOptions, narration: { ...effectiveOptions.narration, voice_id: event.target.value } })}><option value="">选择已导入声音</option>{context.assets.filter(item => item.kind === "voice").map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <label className="qp-field"><span>预设形象</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.avatar.avatar_id} onChange={event => configure({ ...effectiveOptions, avatar: { avatar_id: event.target.value } })}><option value="">选择已导入形象</option>{context.assets.filter(item => item.kind === "avatar").map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <label className="qp-field"><span>预设背景音乐</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.edit.bgm_asset_id || ""} onChange={event => configure({ ...effectiveOptions, edit: { ...effectiveOptions.edit, bgm_asset_id: event.target.value || null } })}><option value="">不加背景音乐</option>{context.assets.filter(item => item.kind === "bgm").map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
          <label className="qp-field"><span>预设包装模板</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.edit.template} onChange={event => configure({ ...effectiveOptions, edit: { ...effectiveOptions.edit, template: event.target.value } })}>{Object.entries({ none: "基础包装", clean: "清晰字幕", warm: "暖色字幕", outline: "醒目描边" }).map(([value, name]) => <option value={value} key={value}>{name}</option>)}</select></label>
          <label className="qp-field"><span>封面制作方式</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.cover.engine || "local"} onChange={event => configure({ ...effectiveOptions, cover: { ...effectiveOptions.cover, engine: event.target.value as "local" | "codebuddy" } })}><option value="codebuddy">AI 自动生成标题和完整封面</option><option value="local">视频选帧与手动排版</option></select></label>{effectiveOptions.cover.engine === "codebuddy" && <p className="qp-muted">使用 CodeBuddy 生图，消耗该账号额度。生成后可在标题封面步骤修改。</p>}
          <label className="qp-field"><span>预设封面模板</span><select disabled={disabled || Boolean(outstanding) || Boolean(pending)} value={effectiveOptions.cover.template} onChange={event => configure({ ...effectiveOptions, cover: { ...effectiveOptions.cover, template: event.target.value } })}>{Object.entries({ default: "默认", dark: "深色", yellow: "醒目黄字", card: "卡片框" }).map(([value, name]) => <option value={value} key={value}>{name}</option>)}</select></label>
          <label className="qp-toggle"><input type="checkbox" checked={effectiveOptions.subtitles.enabled} disabled={disabled || Boolean(outstanding) || Boolean(pending)} onChange={event => configure({ ...effectiveOptions, subtitles: { ...effectiveOptions.subtitles, enabled: event.target.checked } })} /><span>自动生成字幕</span></label></div>
          {(!context.assets.some(item => item.kind === "voice") || !context.assets.some(item => item.kind === "avatar")) && <p className="qp-muted">请先在声音管理与形象管理导入素材，返回后即可配置；无需先生成配音。</p>}
          <label className="qp-field"><span>预设名称</span><input value={draft.value.name} maxLength={80} disabled={disabled} onChange={event => draft.update(previous => ({ ...previous, name: event.target.value }))} placeholder="例如：日常知识口播" /></label><p className="qp-muted">保存声音、形象和包装设置；稿件内容与字幕时间不写入预设。</p><div className="qp-actions"><button type="button" className="pd-secondary" disabled={disabled || !draft.value.name.trim() || !effectiveOptions.narration.voice_id || !effectiveOptions.avatar.avatar_id} onClick={() => savePreset(false)}>另存新预设</button>{preset && <><button type="button" className="pd-secondary" disabled={disabled || !draft.value.name.trim() || !effectiveOptions.narration.voice_id || !effectiveOptions.avatar.avatar_id} onClick={() => savePreset(true)}>更新所选预设</button><button type="button" className="pd-text-button" disabled={disabled} onClick={archivePreset}>归档预设</button></>}</div></details>
      </section>
      <section className="qp-card qp-script"><div className="qp-card-title"><h3>本次确认稿</h3><span>{context.creation?.approved ? `第 ${context.creation.revision} 版 · 已确认` : "尚未确认"}</span></div><strong>{context.creation?.title || "请先确认稿件"}</strong><pre>{context.creation?.body || "回到稿件编辑，保存并确认最新内容后开始。"}</pre><ExecutionStatus mode={mode} onSettings={props.onOpenSettings} disabled={disabled} automaticFees />{mode.execution === "cloud" && preset && !voiceReady && <p className="qp-alert warning">{speechTextTooLong ? `配音文本为 ${speechTextCount} 字，本次配音最多可提交 ${speechTextLimit} 字，请缩短或分段后生成。` : cloud.context ? (!speechModel.enabled ? "所选声音模型暂不可用。" : speechModel.requires_voice_clone ? "请核对声音克隆状态和配音设置。" : "请检查所选模型的配音设置。") : "正在核对云端声音状态。"}<button type="button" disabled={disabled} onClick={() => props.onManual(3)}>前往声音配置</button></p>}<button type="button" className="pd-primary qp-start" disabled={disabled || !readyToStart} onClick={() => start()}>开始一键成片</button>{outstanding && <p className="qp-muted">本稿件已有未完成制作，继续下方任务即可。</p>}</section>
    </div>
    <section className="qp-card qp-progress"><div className="qp-card-title"><h3>本稿件制作进度</h3>{run && <span className={`qp-status ${run.status}`}>{run.status === "waiting_confirmation" && run.fee_policy === "automatic" ? "准备生成" : runStatusNames[run.status]}</span>}</div>
      {visibleRuns.length > 1 && <label className="qp-field qp-run-select"><span>制作记录</span><select value={run?.id || ""} onChange={event => setSelectedRunId(event.target.value)}>{visibleRuns.map(item => <option value={item.id} key={item.id}>{item.preset_snapshot.name} · 稿件第 {item.creation.revision} 版 · {item.status === "waiting_confirmation" && item.fee_policy === "automatic" ? "准备生成" : runStatusNames[item.status]}{item.created_at ? ` · ${new Date(item.created_at).toLocaleString("zh-CN", { hour12: false })}` : ""}</option>)}</select></label>}
      {run ? <><p className="qp-muted">{run.preset_snapshot.name} v{run.preset_snapshot.version} · 稿件第 {run.creation.revision} 版 · {run.execution === "cloud" ? "云端" : "本机"}</p><ol className="qp-steps">{run.steps.map(item => { const job = context.jobs.find(value => value.id === item.job_id || Boolean(item.request_id && value.request_id === item.request_id)); const status = job?.status || item.status; return <li key={item.kind} data-status={status}><span className="qp-step-dot" aria-hidden="true">{["succeeded", "completed"].includes(status) ? "✓" : ""}</span><strong>{jobNames[item.kind]}</strong><span>{stepNames[status] || "待更新"}</span>{job && ["running", "queued"].includes(job.status) && <ProductionTaskFeedback job={job} compact />}{(job?.error?.message || item.error?.message) && <small className="qp-error">{job?.error?.message || item.error?.message}</small>}</li>; })}</ol>
        {run.error?.message && <p role="alert" className="qp-alert error">{run.error.message} 已完成结果仍保留。</p>}
        {!runIsCurrent && activeRun(run) && <p className="qp-alert warning">当前稿件与这条流程的确认版本不一致，不能继续制作或重试。请结束此流程，再用当前已确认稿件开始；已提交任务仍会继续。</p>}
        {run.paused_reason && <p className="qp-muted">{pauseReasons[run.paused_reason] || "制作已暂停，请核对当前阶段后继续。"}</p>}
        <div className="qp-actions">{run.status === "waiting_confirmation" && run.fee_policy !== "automatic" && runIsCurrent && <button type="button" className="pd-primary" disabled={disabled || !run.quote_input || Boolean(pending) || cloud.uncertain} onClick={() => void approve()}>继续制作</button>}{["running", "waiting_confirmation"].includes(run.status) && <button type="button" className="pd-secondary" disabled={disabled} onClick={() => control("pause")}>暂停后续步骤</button>}{["paused", "interrupted"].includes(run.status) && <button type="button" className="pd-primary" disabled={disabled || !runIsCurrent} onClick={() => control("resume")}>{run.paused_reason === "submission_unknown" ? "核对原提交并继续" : ["reconciliation_required", "cloud_result_pending"].includes(run.paused_reason || "") ? "核对原任务并继续" : "继续制作"}</button>}{run.status === "failed" && <button type="button" className="pd-primary" disabled={disabled || !runIsCurrent} onClick={() => control("retry")}>继续失败阶段</button>}{run.status === "completed" && <><a className="pd-primary qp-download" href={quickProductionApi.deliveryUrl(projectId)} download>下载当前发布包</a><button type="button" className="pd-secondary" onClick={() => props.onManual(7)}>进入发布准备</button></>}<button type="button" className="pd-secondary" onClick={() => props.onManual()}>查看并逐步调整</button></div>
        {run.status === "completed" && <p className="qp-muted">发布包使用项目当前选中的结果与已保存的标题和正文；不包含尚未保存的编辑。</p>}
        {activeRun(run) && <div className="qp-actions qp-end-flow"><button type="button" className="pd-text-button" disabled={disabled} onClick={() => control("cancel")}>结束此流程</button><span className="qp-muted">仅停止后续步骤，已提交任务和结果保留。</span></div>}
        {run.status === "cancelled" && <p className="qp-muted">流程已结束，已提交任务仍会继续并可能计费。原生成任务完成或核对结束后，可选择其他预设重新开始。</p>}
        {["running", "paused"].includes(run.status) && <p className="qp-muted">暂停只停止后续步骤，已提交的生成任务仍会完成；重新打开可继续查看。</p>}
      </> : <p className="qp-empty">{loaded ? "应用预设后开始制作，阶段进度会保存在这份稿件下。" : "正在读取制作记录…"}</p>}
      {(mode.execution === "cloud" || run?.execution === "cloud") && <CloudFeedback cloud={cloud} />}
    </section>
    <section className="qp-card qp-products"><div className="qp-card-title"><h3>本稿件结果</h3><span>{products.length} 份可用结果</span></div>{products.length ? <><div className="qp-product-list">{products.map(job => <article key={job.id}><div><strong>{jobNames[job.kind]}</strong><small>{job.output?.duration ? `${job.output.duration.toFixed(2)} 秒 · ` : ""}{new Date(job.created_at).toLocaleString("zh-CN", { hour12: false })}</small></div><div className="qp-actions"><button type="button" className="pd-secondary" aria-pressed={previewId === job.id} onClick={() => setPreviewId(previous => previous === job.id ? "" : job.id)}>预览{jobNames[job.kind]}</button><FileDownloadLink fileUrl={productionFile(job)}>下载</FileDownloadLink><FileLocationButton fileUrl={productionFile(job)} /></div></article>)}</div>{preview && <div className="qp-preview">{preview.kind === "narration" ? <AudioPreview controls preload="metadata" src={productionFile(preview)} aria-label="配音预览" /> : preview.kind === "cover" ? <img src={productionFile(preview)} alt="本稿件封面" /> : <MediaPreview controls preload="metadata" src={productionFile(preview)} aria-label={`${jobNames[preview.kind]}预览`} />}</div>}</> : <p className="qp-empty">还没有生成结果。</p>}
      {jobs.length > 0 && <details className="qp-job-list"><summary>本稿件全部任务 · {jobs.length}</summary>{jobs.map(job => <p key={job.id}><strong>{jobNames[job.kind]}</strong><span>{jobStatuses[job.status]}{job.stale ? " · 已过期" : ""}</span><small>{job.error?.message || job.stage}</small></p>)}</details>}
    </section>
  </section>;
}
