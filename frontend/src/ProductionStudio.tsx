import { ReadFreshnessBoundary } from "./read-freshness";
import { useTaskSpeechFees } from './task-speech-fees';
import AsyncTaskNotice from "./AsyncTaskNotice";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accountReconnect } from "./account-reconnect";
import { api, ApiError, type MediaJob } from "./api";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudPointsChanged, definitiveCloudRejection } from "./cloud-media-api";
import { clearCloudIntent, productionCloudIntent, saveCloudIntent } from "./cloud-submission-intents";
import PublishStudio, { type PublishInitialMetadata } from "./PublishStudio";
import QuickProduction from "./QuickProduction";
import { presetOptionsFromDraft, type PresetOptions, type ProductionRun } from "./quick-production-api";
import { acceptedProductionJob, jobNames, jobRunning, productionApi, type ProductionContext, type ProductionJob, type ProductionKind, type ProductionState, type ProductionStep, type PublishInput } from "./production-api";
import AssetImportDialog, { type ImportKind } from "./generation/GenerationAssetDialog";
import { AvatarStep, NarrationStep } from "./production/AudioAvatarSteps";
import EditingStep, { editOptions } from "./production/EditingStep";
import { coverOptions } from "./production/CoverStep";
import TitleCoverWorkspace from "./production/TitleCoverWorkspace";
import { JobHistory, ProductionModal } from "./production/common";
import CloudRecoveryActions from "./production/CloudRecoveryActions";
import VideoAspectChoice from "./VideoAspectChoice";
import { assetFitsAspect, aspectName, type VideoAspect } from "./video-aspect";
import { pictureAspect, templateAspects } from "./template-browser-model";
import { editEffectsApi as aspectCatalogApi } from "./edit-effects-api";
import { canonicalProductionOptions, defaultLayer, initialProductionDraft, isProductionDraft, stableSignature, narrationDraftOptions, narrationExtraSettings, type ProductionDraft } from "./production/types";
import useMediaExecution from "./useMediaExecution";
import "./production-studio.css";
import { workflowTaskIdentity, type WorkflowTaskIdentity } from "./workflow-navigation";
import WorkflowExecutionProgress, { useWorkflowExecution } from "./WorkflowExecutionProgress";
import { workflowExecutionApi } from "./workflow-execution-api";
import type { WorkflowLocation, TaskTarget } from "./task-records";

export interface ProductionStudioProps {
  taskAspect?: VideoAspect;
  onTaskAspect?: (aspect: VideoAspect) => boolean | void;
  onNavigateTask?: (target: TaskTarget) => void;
  executionLocation?: WorkflowLocation | null;
  projectId: string; userId: string; active: boolean; step: ProductionStep;
  historyRequest?: number;
  onStepChange?: (step: ProductionStep) => void;
  onTaskIdentity?: (identity: WorkflowTaskIdentity | null) => void;
  onAuthError: (error: unknown) => void; onState: (state: ProductionState) => void; onOpenSettings: () => void; onOpenPublishSettings?: () => void;
  onPublishVideo?: (job: MediaJob, metadata: PublishInitialMetadata) => void;
}
const stepKinds: Record<ProductionStep, ProductionKind> = { 3: "narration", 4: "avatar", 5: "edit", 6: "cover", 7: "cover" };
const errorText = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";
function sourceKey(value: string) { let hash = 2166136261; for (const point of value) { hash ^= point.codePointAt(0) || 0; hash = Math.imul(hash, 16777619); } return (hash >>> 0).toString(36); }

/** Parent supplies ReferenceWorkflowShell and navigation; this component never publishes automatically. */
export default function ProductionStudio(props: ProductionStudioProps) { return props.projectId ? <ProductionLoader key={`${props.userId}:${props.projectId}`} {...props} /> : <EmptyProduction {...props} />; }
function EmptyProduction(props: ProductionStudioProps) {
  const onState = useRef(props.onState); onState.current = props.onState;
  useEffect(() => { onState.current({ artifact: { label: "当前结果", state: "empty" }, statusText: "先确认稿件", busy: false, canNext: false, unlockedSteps: [] }); }, []);
  return <div className="pd-studio"><div className="pd-panel"><h3>请先确认口播稿</h3><p className="pd-muted">在改写文案中保存并确认稿件后，可继续生成媒体。</p></div></div>;
}
function ProductionLoader(props: ProductionStudioProps) {
  const [context, setContext] = useState<ProductionContext | null>(null);
  const latestContext = useRef<ProductionContext | null>(null);
  const lastReadAt = useRef<number | null>(null);
  const workflowRunning = useRef(true);
  const wakeReader = useRef<(() => void) | null>(null);
  const [readError, setReadError] = useScopedError();
  const [loading, setLoading] = useState(false);
  const alive = useRef(true);
  const stopped = useRef(false);
  const reading = useRef<Promise<void> | null>(null);
  const callbacks = useRef(props); callbacks.current = props;
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const refresh = useCallback(async (force = false) => {
    if (stopped.current) return;
    if (reading.current) {
      if (!force) return reading.current;
      try { await reading.current; } catch { /* A fresh read can recover a failed poll. */ }
      if (stopped.current) return;
      if (reading.current) return reading.current;
    }
    setLoading(true);
    const pending = productionApi.context(props.projectId).then(value => { if (alive.current) { lastReadAt.current = Date.now(); latestContext.current = value; setContext(value); setReadError(""); } }).catch(error => {
      if (!alive.current) return;
      if (error instanceof ApiError && isAuthenticationError(error)) { stopped.current = true; callbacks.current.onAuthError(error); }
      else setReadError(`进度暂未更新。${lastReadAt.current ? `上次更新于 ${new Date(lastReadAt.current).toLocaleTimeString()}。` : ""}${errorText(error)}`);
      throw error;
    }).finally(() => { reading.current = null; if (alive.current) setLoading(false); });
    reading.current = pending;
    return pending;
  }, [props.projectId]);
  useEffect(() => {
    if (!props.active || stopped.current) return;
    let cancelled = false; let polling = false; let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (cancelled || polling) return;
      polling = true;
      try { if (!document.hidden) await refresh(); } catch { /* Visible error preserves the last context. */ }
      finally { polling = false; }
      const value = latestContext.current;
      const pending = workflowRunning.current || !value || Boolean(value.unresolved_cloud_jobs?.length) || value.jobs.some(job => ["queued", "running", "reconciliation_required"].includes(job.status));
      if (!cancelled && !stopped.current) timer = setTimeout(() => void poll(), document.hidden || !pending ? 15000 : 3500);
    }
    const wake = () => { clearTimeout(timer); void poll(); };
    const unsubscribe = accountReconnect.onRecovered(session => { if (session.status === "authenticated") wake(); });
    wakeReader.current = wake;
    const visible = () => { if (!document.hidden) wake(); };
    document.addEventListener("visibilitychange", visible);
    void poll();
    return () => { cancelled = true; unsubscribe(); clearTimeout(timer); document.removeEventListener("visibilitychange", visible); if (wakeReader.current === wake) wakeReader.current = null; };
  }, [props.active, refresh]);
  const onActivity = useCallback((running: boolean) => {
    const wasRunning = workflowRunning.current;
    workflowRunning.current = running;
    if (running && !wasRunning && callbacks.current.active && !document.hidden) wakeReader.current?.();
  }, []);
  useEffect(() => { if (!context) callbacks.current.onState({ artifact: { label: "当前结果", state: readError ? "failed" : "empty", summary: readError || "正在读取项目" }, statusText: readError ? "读取失败" : "正在读取", busy: loading, canNext: false }); }, [context, readError, loading]);
  if (!context) return <div className="pd-studio"><div className="pd-alert" role={readError ? "alert" : "status"}>{readError || "正在读取稿件、素材与生成能力…"}{readError && <button type="button" className="pd-secondary" disabled={loading} onClick={() => void refresh().catch(() => {})}>重新读取</button>}</div></div>;
  return <ReadFreshnessBoundary stale={Boolean(readError)}><ProductionWorkspace key={`${context.creation?.id || "empty"}:${context.creation?.revision || 0}`} {...props} context={context} refresh={refresh} readError={readError} onActivity={onActivity} /></ReadFreshnessBoundary>;
}
function ProductionWorkspace({ context, refresh, readError, onActivity, ...props }: ProductionStudioProps & { context: ProductionContext; refresh: (force?: boolean) => Promise<void>; readError: string; onActivity: (running: boolean) => void }) {
  const { projectId, userId, active, step, onAuthError, onOpenSettings } = props;
  const mediaMode = useMediaExecution(active, onAuthError);
  const draft = useLocalDraft({ userId, kind: `production:${projectId}:${context.creation?.id || "empty"}:${context.creation?.revision || 0}`, initialValue: () => initialProductionDraft(context), validate: isProductionDraft });

  const [editingAspect, setEditingAspect] = useState<VideoAspect | null>(null);
  const [quickOpen, setQuickOpen] = useState(false);
  const [quickRun, setQuickRun] = useState<ProductionRun | null>(null);
  const execution = useWorkflowExecution(projectId, active, onAuthError);
  const requestedExecution = useWorkflowExecution(projectId, active && Boolean(props.executionLocation?.run_id), onAuthError, props.executionLocation?.run_id);
  const sourceRun = props.executionLocation?.run_id ? requestedExecution.execution : execution.execution;
  const selectedAspect = sourceRun?.control_mode === "automatic" ? sourceRun.video_aspect : props.taskAspect || draft.value.videoAspect || sourceRun?.video_aspect;
  const form = useMemo(() => selectedAspect ? {...draft.value, videoAspect:selectedAspect} : draft.value, [selectedAspect,draft.value]);
  const trackingWorkflow = !execution.resolved || Boolean(execution.error)
    || [execution.execution, requestedExecution.execution, quickRun].some(run => run && ["running", "waiting_confirmation"].includes(run.status));
  useEffect(() => { onActivity(trackingWorkflow); }, [trackingWorkflow, onActivity]);
  const isV2Execution = execution.execution?.schema_version === 2 || requestedExecution.execution?.schema_version === 2;
  const legacyQuickReady = execution.resolved && !isV2Execution && (!props.executionLocation?.run_id || requestedExecution.resolved);
  useEffect(() => { if (isV2Execution) { setQuickOpen(false); setQuickRun(null); } }, [isV2Execution]);
  useEffect(() => { setQuickOpen(legacyQuickReady && props.executionLocation?.workflow_action === "resume"); }, [step, props.executionLocation, legacyQuickReady]);

  const formRef = useRef(form); formRef.current = form;
  const confirm = useConfirmDialog(active);
  const confirmTaskFee = useTaskSpeechFees(active);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [notice, updateNotice] = useFeedbackNotice(active);
  const currentStep = useRef(step); currentStep.current = step;
  const setNotice = (value: string) => { if (currentStep.current === step) updateNotice(value); };
  useEffect(() => { updateNotice(""); }, [step]);
  const [importKind, setImportKind] = useState<ImportKind | null>(null);
  const [importAudioPurpose, setImportAudioPurpose] = useState<"emotion" | "driving">("emotion");
  const [publishInput, setPublishInput] = useState<PublishInput | null>(null);
  const [readingVideo, setReadingVideo] = useState(false);
  const videoRead = useRef<ReturnType<typeof productionApi.refreshVideo> | null>(null);
  const [publishError, setPublishError] = useScopedError();
  const [publishTick, setPublishTick] = useState(0);
  const [publishBatchId, setPublishBatchId] = useState("");
  useEffect(() => { if (props.executionLocation?.run_id && props.executionLocation.step === 7 && !props.executionLocation.publishing_batch_id) setPublishBatchId(""); }, [props.executionLocation]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [recoveryOpen, setRecoveryOpen] = useState(false);
  const [recoveryError, setRecoveryError] = useState("");
  const [recoveryIds, setRecoveryIds] = useState<string[]>([]);
  const recoveryCandidates = [...new Map([...(context.unresolved_cloud_jobs || []), ...context.jobs.filter(job => job.execution === "cloud" && job.status === "failed" && (job.cloud_recovery?.can_continue || job.cloud_recovery?.can_retry_assembly))].map(job => [job.id, job])).values()];
  const recoveryJobs = [...new Map([...recoveryCandidates, ...context.jobs.filter(job => recoveryIds.includes(job.id))].map(job => [job.id, job])).values()];
  const openRecovery = () => { setRecoveryError(""); setRecoveryIds(recoveryCandidates.map(job => job.id)); setRecoveryOpen(true); };
  const [titleCoverState, setTitleCoverState] = useState<ProductionState | null>(null);
  const previousHistoryRequest = useRef(props.historyRequest || 0);
  const alive = useRef(true);
  const locked = useRef(false);
  const authStopped = useRef(false);
  const onState = useRef(props.onState); onState.current = props.onState;
  const lastState = useRef("");
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { const request = props.historyRequest || 0; if (request !== previousHistoryRequest.current) { previousHistoryRequest.current = request; setHistoryOpen(true); } }, [props.historyRequest]);
  const fail = (failure: unknown) => { if (failure instanceof ApiError && isAuthenticationError(failure)) { authStopped.current = true; onAuthError(failure); } else if (alive.current) setError(errorText(failure)); };
  const activeJobs = context.jobs.filter(jobRunning);
  const pendingCloud = Object.entries(form.requests).filter(([, request]) => request && (request.payload?.options.execution === "cloud" || !request.payload && request.signature.includes('"execution":"cloud"')));
  const draftBlocked = Boolean(busy || authStopped.current || draft.status.state === "conflict" || draft.status.state === "error" || pendingCloud.length);
  const blocked = draftBlocked || !context.creation?.approved;
  const automaticLocked = !execution.resolved || Boolean(execution.error) || Boolean(execution.execution?.control_mode === "automatic" && !execution.execution.goal_completed && !["completed", "cancelled", "stale"].includes(execution.execution.status));
  const cloudRecoveryPending = Boolean(context.unresolved_cloud_jobs?.length);
  const legacyRunBusy = Boolean(!isV2Execution && quickRun && (["running", "waiting_confirmation"].includes(quickRun.status)
    || quickRun.steps.some(item => {
      const current = context.jobs.find(job => job.id === item.job_id || (item.request_id && job.request_id === item.request_id));
      return ["submitting", "queued", "running", "reconciliation_required"].includes(current?.status || item.status);
    })));
  // Keep every submission guard; cloud recovery does not imply automatic control.
  const submissionBlocked = automaticLocked || cloudRecoveryPending || legacyRunBusy;
  const generating = activeJobs.some(job => [stepKinds[step], ...(step === 4 ? ["narration"] : step === 5 ? ["captions"] : step === 6 ? ["metadata"] : [])].includes(job.kind));
  const currentKind = stepKinds[step];
  function selected(kind: ProductionKind) { return context.creation?.approved ? context.jobs.find(job => job.id === context.workspace.selected[kind] && job.status === "succeeded" && !job.stale && job.creation_id === context.creation?.id && job.revision === context.creation.revision) : undefined; }
  const narration = selected("narration"), avatar = selected("avatar"), edit = selected("edit"), cover = selected("cover");
  const selectedCurrent = selected(currentKind);
  function latest(kind: ProductionKind) { return context.jobs.filter(job => job.kind === kind && !job.stale && job.creation_id === context.creation?.id && job.revision === context.creation?.revision).sort((a, b) => b.created_at.localeCompare(a.created_at))[0]; }
  const result = latest(currentKind);
  function optionsFor(kind: ProductionKind): Record<string, unknown> {
    if (kind === "narration") return narrationDraftOptions(form);
    if (kind === "avatar") return { shots: form.avatarMode === "single" ? [{ avatar_id: form.avatarId, duration: narration?.output?.duration || 0 }] : form.shots };
    if (kind === "edit") return editOptions(form);
    if (kind === "cover") return coverOptions(form);
    return {};
  }
  function matchesSettings(job?: ProductionJob) {
    if (!job) return false;
    if (job.kind === "edit" && (job.output?.engine === "external_edit" || job.output?.engine === "openfilm")) return true;
    if (job.kind === "narration" && job.inputs.options?.source_audio_asset_id) return true;
    // Numbered results are immutable choices. Editing the next request never invalidates an adopted video.
    if (job.kind === "edit" && job.inputs.options?.effect_id) return true;
    const expected = optionsFor(job.kind);
    // A retained cloud-model draft is inactive while the selected route is local.
    // Keep the draft for switching back, without invalidating local audio.
    const execution = mediaMode.ready ? mediaMode.execution : job.inputs.options?.execution || job.execution;
    if (job.kind === "narration" && execution === "local") delete expected.model_code;
    return stableSignature(canonicalProductionOptions(job.kind, job.inputs.options || {}, narration?.output?.duration)) === stableSignature(canonicalProductionOptions(job.kind, expected, narration?.output?.duration));
  }
  const narrationValid = matchesSettings(narration);
  const chooseArticlePictures = Boolean(context.article_short && execution.resolved && !execution.execution && !execution.error);
  const noPresenter = execution.execution?.presenter_mode === "narration" || chooseArticlePictures && form.articlePicturesOnly === true;
  const editSource = noPresenter ? narration : avatar;
  const avatarValid = Boolean(narrationValid && narration && avatar?.source_job_id === narration.id && matchesSettings(avatar));
  const editValid = Boolean((noPresenter ? narrationValid : avatarValid) && editSource && edit?.source_job_id === editSource.id && matchesSettings(edit));
  const coverValid = context.workspace.title_cover ? Boolean(editValid && context.workspace.title_cover.ready && context.workspace.title_cover.source_job_id === edit?.id) : Boolean(editValid && edit && cover?.source_job_id === edit.id && matchesSettings(cover));
  const settingsChanged = Boolean(step !== 6 && selectedCurrent && step !== 7 && !matchesSettings(selectedCurrent));
  const metadataMismatch = stableSignature(context.workspace.metadata) !== stableSignature(form.metadataBase);
  const metadataReady = Boolean(form.metadata.title.trim());
  const nextAction = useRef<() => void>(() => {});
  const next = useCallback(() => nextAction.current(), []);
  useEffect(() => {
    if (cover?.output?.publish_metadata && !formRef.current.metadataDirty
      && stableSignature(context.workspace.metadata) === stableSignature(cover.output.publish_metadata)) {
      draft.update(previous => ({ ...previous, metadata: context.workspace.metadata, metadataBase: context.workspace.metadata, metadataDirty: false }));
    }
  }, [cover?.id, stableSignature(context.workspace.metadata)]);
  const unlocked = [context.creation?.approved ? 3 : 0, narrationValid && !noPresenter ? 4 : 0, (noPresenter ? narrationValid : avatarValid) ? 5 : 0, editValid ? 6 : 0, coverValid && !metadataMismatch && metadataReady ? 7 : 0].filter(Boolean).join(",");
  const upstreamValid = step === 3 || step === 4 && Boolean(narrationValid && narration && selectedCurrent?.source_job_id === narration.id) || step === 5 && Boolean((noPresenter ? narrationValid : avatarValid) && editSource && selectedCurrent?.source_job_id === editSource.id) || step >= 6 && Boolean(editValid && edit && selectedCurrent?.source_job_id === edit.id);
  const canNext = Boolean(step !== 7 && selectedCurrent && upstreamValid && !settingsChanged && !generating && !blocked && !submissionBlocked && !readingVideo && !readError && (step !== 6 || metadataReady && !metadataMismatch));
  const artifactState = readError ? "stale" : error ? "failed" : generating ? "running" : settingsChanged || selectedCurrent && !upstreamValid || step >= 6 && (form.metadataDirty || metadataMismatch) ? "stale" : selectedCurrent ? "ready" : result?.status === "failed" ? "failed" : "empty";
  const statusText = readError ? "进度暂未更新" : step === 7 ? publishBatchId ? "查看提交结果" : "发布准备" : busy === "continue" ? "正在保存文案" : generating ? "正在生成" : settingsChanged ? "设置已修改" : step === 6 && metadataMismatch ? "请核对最新保存的文案" : step === 6 && !metadataReady ? "请填写标题" : step === 6 && form.metadataDirty ? "下一步自动保存" : canNext ? "已选用" : selectedCurrent ? "请核对当前输入" : "未选用结果";
  const summary = step === 7 ? publishInput?.title || context.creation?.title : selectedCurrent ? `稿件 v${selectedCurrent.revision}${selectedCurrent.output?.duration ? ` · ${selectedCurrent.output.duration.toFixed(2)} 秒` : ""}` : result?.stage || context.creation?.title;
  useEffect(() => {
    const state: ProductionState = step === 6 && titleCoverState ? { ...titleCoverState, busy: titleCoverState.busy || readingVideo, canNext: titleCoverState.canNext && !readingVideo } : { artifact: { label: step === 7 ? "发布状态" : `当前${jobNames[currentKind]}`, state: artifactState, summary }, statusText, busy: Boolean(busy || generating || submissionBlocked), canNext, unlockedSteps: unlocked ? unlocked.split(",").map(Number) : [], next };
    if (cloudRecoveryPending) { state.statusText = "云端任务待核对"; state.busy = true; state.canNext = false; }
    if (readError) { state.statusText = "进度暂未更新"; state.canNext = false; state.artifact = { ...state.artifact, state: "stale", summary: "显示上次读取的任务状态" }; }
    const signature = stableSignature(state); if (lastState.current === signature) return; lastState.current = signature; onState.current(state);
  }, [step, currentKind, artifactState, summary, statusText, busy, generating, submissionBlocked, readingVideo, canNext, unlocked, titleCoverState, readError, cloudRecoveryPending]);
  function configureQuick(options: PresetOptions) {
    const saved = draft.update(previous => ({ ...previous,
      voiceId: options.narration.voice_id, speed: options.narration.speed, emotion: options.narration.emotion,
      speechModelCode: options.narration.model_code || "provider-default", speechSettings: narrationExtraSettings(options.narration),
      avatarId: options.avatar.avatar_id || "", avatarQuality: options.avatar.quality, avatarMode: options.avatar.shots?.length ? "multi" : "single",
      shots: options.avatar.shots?.map(shot => ({ avatar_id: shot.avatar_id, duration: 0 })) || [], shotWeights: options.avatar.shots?.map(shot => shot.weight), shotWeightsAudioId: undefined, style: { ...options.subtitles.style },
      bgmId: options.edit.bgm_asset_id || "", editTemplate: options.edit.template,
      voiceVolume: options.edit.voice_volume, bgmVolume: options.edit.bgm_volume, removeSilence: options.edit.remove_silence,
      coverEngine: options.cover.engine || "local", coverInstruction: options.cover.instruction || "", coverReferenceJobId: "",
      videoAspect: options.video_aspect || (options.cover.width > options.cover.height ? "landscape" : "portrait"), coverWidth: options.cover.width, coverHeight: options.cover.height, coverFont: options.cover.font,
      coverTemplate: options.cover.template, mask: { ...options.cover.mask }, backgroundId: options.cover.background_asset_id || "",
      layers: previous.layers.length ? previous.layers.map((layer, index) => index ? layer : ({ ...layer, font_size: options.cover.font_size, color: options.cover.color }))
        : [{ ...defaultLayer(), font_size: options.cover.font_size, color: options.cover.color }],
    }));
    if (saved) props.onTaskAspect?.(options.video_aspect || (options.cover.width > options.cover.height ? "landscape" : "portrait"));
    return saved;
  }
  async function applyQuickPreset(options: PresetOptions) {
    if (draftBlocked || submissionBlocked) return false;
    if (!await confirm({ title: "应用这份制作预设？", message: "将更新本次声音、形象、字幕样式、配乐和封面配置。稿件、已有结果和未保存的发布文案会保留。", confirmLabel: "应用预设", cancelLabel: "保留当前设置" })) return false;
    if (!alive.current) return false;
    return configureQuick(options);
  }
  async function openManual(target: ProductionStep = step) {
    if (!execution.resolved || execution.error) { setError("请先读取最新制作进度，再转为逐步制作。"); execution.refresh(); return; }
    if (execution.execution?.control_mode === "automatic") {
      if (!execution.execution.allowed_actions.includes("takeover")) { setError("当前任务仍在处理，请稍后再转为逐步制作。"); return; }
      try {
        const result = await workflowExecutionApi.takeover(execution.execution.id, execution.execution.version);
        if (!alive.current) return;
        if (result.execution.control_mode !== "manual") { setError("自动制作尚未停止，请刷新后重试。"); return; }
        execution.setExecution(result.execution);
      } catch (failure) { fail(failure); execution.refresh(); return; }
    }
    if (!quickRun) { setQuickOpen(false); props.onStepChange?.(target); return; }
    try {
      const latest = await productionApi.context(projectId);
      if (!alive.current) return;
      const restored = initialProductionDraft(latest);
      const previous = formRef.current;
      const valid = (kind: ProductionKind) => latest.jobs.find(job => job.id === latest.workspace.selected[kind]
        && job.status === "succeeded" && !job.stale && job.creation_id === latest.creation?.id && job.revision === latest.creation.revision);
      const subtitleJob = valid("captions");
      const next = { ...previous,
        ...(valid("narration") ? { voiceId: restored.voiceId, speed: restored.speed, emotion: restored.emotion,
          speechModelCode: restored.speechModelCode, speechSettings: restored.speechSettings } : {}),
        ...(valid("avatar") ? { avatarMode: restored.avatarMode, avatarId: restored.avatarId, shots: restored.shots } : {}),
        ...(valid("edit") ? { captions: restored.captions, captionSourceJobId: restored.captionSourceJobId,
          style: restored.style, editTitle: restored.editTitle, editSubtitle: restored.editSubtitle,
          bgmId: restored.bgmId, voiceVolume: restored.voiceVolume, bgmVolume: restored.bgmVolume,
          removeSilence: restored.removeSilence, editTemplate: restored.editTemplate }
          : subtitleJob?.output?.segments ? { captions: subtitleJob.output.segments, captionSourceJobId: subtitleJob.source_job_id || "" } : {}),
        ...(valid("cover") ? { frame: restored.frame, coverWidth: restored.coverWidth, coverHeight: restored.coverHeight,
          coverEngine: restored.coverEngine, coverInstruction: restored.coverInstruction, coverReferenceJobId: restored.coverReferenceJobId,
          coverTemplate: restored.coverTemplate, layers: restored.layers, coverFont: restored.coverFont,
          mask: restored.mask, backgroundId: restored.backgroundId } : {}),
      };
      if (stableSignature(next) !== stableSignature(previous) && !await confirm({ title: "载入当前结果的制作设置？", message: "将载入当前已选音视频、字幕和封面设置，替换本页的制作设置。未保存的发布标题与正文会保留。", confirmLabel: "载入并查看", cancelLabel: "保留当前编辑" })) return;
      if (!alive.current || formRef.current !== previous) return;
      if (!draft.update(next)) return;
      await refresh();
      if (alive.current) { setQuickOpen(false); props.onStepChange?.(target); }
    } catch (failure) { fail(failure); }
  }
  async function changeAspect(aspect: VideoAspect, confirmed = false) {
    if (!active || aspectLocked || (aspect === selectedAspect && draft.value.videoAspect === aspect)) return;
    const initial = formRef.current;
    const selections = initial.editEffectIdsBySource || {};
    const avatars = new Set(context.assets.filter(a => !assetFitsAspect(a,aspect)).map(a => a.id));
    const avatarChanged = avatars.has(initial.avatarId) || initial.shots.some(s => avatars.has(s.avatar_id));
    try {
      const ids = Object.values(selections).flat();
      const effects = ids.length ? (await aspectCatalogApi.catalog(true,true)).items : [];
      const incompatible = new Set(effects.filter(e => templateAspects(e).length && !templateAspects(e).includes(aspect)).map(e => e.id));
      const sourceConflict = !!avatar && !!pictureAspect(avatar.output?.width,avatar.output?.height) && pictureAspect(avatar.output?.width,avatar.output?.height) !== aspect;
      if (!confirmed && (avatarChanged || sourceConflict || ids.some(id => incompatible.has(id))) && !await confirm({
        title: "修改成片比例？", message: "不匹配的形象或剪辑模板需要重新选择。已有配音和成片会保留。", confirmLabel: "确认修改", cancelLabel: "保留原比例",
      })) return;
      if (!alive.current || formRef.current !== initial) return;
      const saved = draft.update(previous => ({...previous,videoAspect:aspect,
        avatarId: avatars.has(previous.avatarId) ? "" : previous.avatarId,
        ...(avatarChanged ? {shots:previous.shots.filter(s => !avatars.has(s.avatar_id)),shotWeights:undefined} : {}),
        editEffectIdsBySource:Object.fromEntries(Object.entries(previous.editEffectIdsBySource || {}).map(([key,list])=>[key,list.filter(id=>!incompatible.has(id))])),
      }));
      if (saved) { if (props.taskAspect !== aspect) props.onTaskAspect?.(aspect); setEditingAspect(null); }
    } catch (e) { setError(errorText(e)); }
  }
  function change<K extends keyof ProductionDraft>(key: K, value: ProductionDraft[K]) { return draft.update(previous => ({ ...previous, [key]: value, ...(key === "metadata" ? { metadataDirty: true } : {}) })); }
  async function execute(label: string, action: () => Promise<void>, propagate = false) {
    if (locked.current || authStopped.current || ["conflict", "error"].includes(draft.status.state)) {
      if (propagate) throw new Error("当前操作尚未完成，请先处理原提交或草稿冲突。");
      return;
    }
    locked.current = true; setBusy(label); setError(""); setNotice("");
    try { await action(); }
    catch (failure) { fail(failure); if (propagate) throw failure; }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  function clearRequest(kind: ProductionKind, cloudRequestId?: string) {
    if (cloudRequestId) clearCloudIntent(userId, cloudRequestId);
    return draft.update(previous => ({ ...previous, requests: { ...previous.requests, [kind]: undefined } }));
  }
  async function runJob(kind: ProductionKind, options: Record<string, unknown>, sourceId?: string): Promise<void> {
    return execute(`start:${kind}`, async () => {
      if (options.execution === "cloud" && Object.values(formRef.current.requests).some(request => request && (request.payload?.options.execution === "cloud" || !request.payload && request.signature.includes('"execution":"cloud"')))) throw new Error("原云端提交尚未确认，请先核对并恢复原提交。");
      if (!context.creation?.approved) throw new Error("请先确认最新稿件，再生成媒体。");
      if (kind === "avatar" && (!narrationValid || sourceId !== narration?.id) || ["edit", "captions"].includes(kind) && (!(noPresenter ? narrationValid : avatarValid) || sourceId !== editSource?.id) || ["cover", "metadata"].includes(kind) && (!editValid || sourceId !== edit?.id)) throw new Error("上游设置或结果已变化，请先回到前一步重新生成并选用有效结果。");
      if (kind === "cover" && (formRef.current.metadataDirty || metadataMismatch)) await persistMetadata();
      const { economy_avatar: economyAvatar, ...serverOptions } = options;
      const payload = { project_id: projectId, kind, ...(sourceId ? { source_job_id: sourceId } : {}), options: structuredClone(serverOptions) };
      const signature = stableSignature({ ...payload, creation: context.creation.id, revision: context.creation.revision });
      const remembered = formRef.current.requests[kind];
      const requestId = remembered?.signature === signature ? remembered.id : crypto.randomUUID();
      const fullPayload = { ...payload, request_id: requestId };
      if (sourceId && ['edit', 'captions'].includes(kind) && !await confirmTaskFee({ scope: 'production', source_id: sourceId, request_id: requestId,
        operations: kind === 'captions' ? ['speech_transcribe'] : ['speech_transcribe', 'speech_align'] }, kind === 'captions' ? '生成字幕' : '开始剪辑')) return;
      const saved = draft.update(previous => ({ ...previous, requests: { ...previous.requests, [kind]: { signature, id: requestId, payload: fullPayload } } }));
      if (!saved) throw new Error("原提交记录未能保存在本机，已停止生成。请先处理草稿保存问题，再核对并恢复原提交。");
      if (options.execution === "cloud") saveCloudIntent(userId, productionCloudIntent(fullPayload, kind === "avatar" && context.assets.some(asset => asset.id === formRef.current.avatarId && asset.kind === "avatar_image"), economyAvatar === true));
      try { await productionApi.start(fullPayload); }
      catch (failure) { if (definitiveCloudRejection(failure)) clearRequest(kind, options.execution === "cloud" ? requestId : undefined); throw failure; }
      clearRequest(kind, options.execution === "cloud" ? requestId : undefined); cloudPointsChanged();
      await refresh(); if (alive.current) setNotice(options.source_audio_asset_id ? "" : `${jobNames[kind]}已提交，进度会自动更新。`);
    }, options.execution === "cloud");
  }
  function recoverRequest(kind: ProductionKind) {
    void execute(`recover:${kind}`, async () => {
      const remembered = formRef.current.requests[kind];
      const payload = remembered?.payload;
      if (!remembered || !payload) throw new Error("原记录缺少完整提交内容，请联系管理员核对，暂时无法恢复生成。");
      if (!draft.update(previous => ({ ...previous, requests: { ...previous.requests, [kind]: { ...remembered, payload: structuredClone(payload) } } }))) throw new Error("原提交记录仍无法保存，已停止恢复。请先处理本机存储或草稿冲突。");
      saveCloudIntent(userId, productionCloudIntent(payload));
      const existing = (await productionApi.jobs(payload.project_id)).items.find(job => job.request_id === payload.request_id);
      if (!existing) {
        try { await productionApi.start(payload); }
        catch (failure) { if (definitiveCloudRejection(failure)) clearRequest(kind, payload.request_id); throw failure; }
      } else acceptedProductionJob({ job: existing }, payload);
      clearRequest(kind, payload.request_id); cloudPointsChanged();
      await refresh(true); if (alive.current) setNotice("已核对并恢复原提交，沿用原请求和已确认报价。");
    });
  }
  async function applyCaptions(job: ProductionJob) {
    if (job.stale || job.status !== "succeeded" || !job.output?.segments || !avatar) return;
    const parent = context.jobs.find(item => item.id === job.source_job_id);
    if (job.source_job_id !== avatar.id && parent?.source_job_id !== avatar.id) { setError("这份字幕来自另一份视频，请使用当前视频生成的字幕。"); return; }
    if (formRef.current.captions.length && !await confirm({ title: "载入这份字幕？", message: "将替换当前字幕和对应的素材设置，已有生成任务仍保留。", confirmLabel: "载入字幕", cancelLabel: "保留修改" })) return;
    draft.update(previous => ({ ...previous, captions: job.output!.segments!.map(segment => ({ ...segment })), captionSourceJobId: avatar.id })); setNotice("字幕已载入，可以逐行校对并添加画面素材。");
  }
  async function applyMetadata(job: ProductionJob) {
    if (job.stale || job.status !== "succeeded" || !job.output?.title || job.source_job_id !== edit?.id) return;
    if (formRef.current.metadataDirty && !await confirm({ title: "应用生成的标题文案？", message: "将替换正在编辑的标题、描述、标签和封面文字。已保存内容仍保留在任务记录中。", confirmLabel: "应用这组文案", cancelLabel: "保留我的修改" })) return;
    const generated = { title: job.output.title, description: job.output.description || "", tags: job.output.tags || [], cover_lines: job.output.cover_lines || [] };
    draft.update(previous => ({ ...previous, metadata: generated, metadataBase: context.workspace.metadata, metadataDirty: true, layers: generated.cover_lines.length ? generated.cover_lines.map((text, index) => ({ ...(previous.layers[index] || { ...defaultLayer(index), x: previous.coverWidth / 2, y: Math.min(previous.coverHeight - 100, previous.coverHeight / 2 + index * 140) }), text })) : previous.layers })); setNotice("生成文案已带入，可继续修改，下一步自动保存。");
  }
  function selectJob(job: ProductionJob) { if (job.kind === "captions") { void applyCaptions(job); return; } if (job.kind === "metadata") { void applyMetadata(job); return; } void execute("select", async () => { await productionApi.select(projectId, job.kind, job.id); if (job.kind === "cover") { const restored = initialProductionDraft({ ...context, workspace: { ...context.workspace, selected: { ...context.workspace.selected, cover: job.id } } }); draft.update(previous => ({ ...previous, coverEngine: restored.coverEngine, coverInstruction: restored.coverInstruction, coverReferenceJobId: restored.coverReferenceJobId, coverWidth: restored.coverWidth, coverHeight: restored.coverHeight, frame: restored.frame, layers: restored.layers, coverTemplate: restored.coverTemplate, coverFont: restored.coverFont, backgroundId: restored.backgroundId, mask: restored.mask })); } await refresh(); if (alive.current) setNotice(`已选用这份${jobNames[job.kind]}。`); }); }
  async function persistMetadata() {
    const original = formRef.current.metadata, base = formRef.current.metadataBase;
    const saving = { title: original.title.trim(), description: original.description.trim(), tags: original.tags.map(tag => tag.trim()).filter(Boolean), cover_lines: original.cover_lines.map(line => line.trim()).filter(Boolean) };
    if (!saving.title) throw new Error("请填写标题后继续，当前输入已保留。");
    const latest = await productionApi.context(projectId);
    if (latest.creation?.id !== context.creation?.id || latest.creation?.revision !== context.creation?.revision
      || stableSignature(latest.workspace.selected) !== stableSignature(context.workspace.selected)) throw new Error("当前稿件或已选结果发生变化，请核对后继续；编辑的文案仍保留。");
    // A retry after a lost response may already have saved exactly these words.
    if (stableSignature(latest.workspace.metadata) !== stableSignature(base) && stableSignature(latest.workspace.metadata) !== stableSignature(saving)) throw new Error("另一窗口已更新发布文案，请核对最新内容；当前输入仍保留。");
    const workspace = stableSignature(latest.workspace.metadata) === stableSignature(saving) ? latest.workspace
      : (await productionApi.metadata(projectId, { expected_version: latest.workspace.version, ...saving })).workspace;
    if (!alive.current) return;
    let changed = false;
    const saved = draft.update(previous => {
      changed = stableSignature(previous.metadata) !== stableSignature(original);
      return { ...previous, metadataBase: workspace.metadata, metadata: changed ? previous.metadata : workspace.metadata, metadataDirty: changed };
    });
    if (!saved || changed) throw new Error("文案已保存，但当前输入还有新的修改，请保留本页并重试下一步。");
    await refresh(true);
  }
  nextAction.current = () => {
    if (!canNext || !active) return;
    void execute("continue", async () => {
      if (step === 6) await persistMetadata();
      if (alive.current && currentStep.current === step) props.onStepChange?.((noPresenter && step === 3 ? 5 : step + 1) as ProductionStep);
    });
  };
  const publishSignature = `${context.workspace.title_cover?.version || 0}:${edit?.id || ""}:${cover?.id || ""}:${sourceKey(stableSignature(context.workspace.metadata))}`;
  function readExternalVideo() {
    if (!videoRead.current) {
      setReadingVideo(true);
      videoRead.current = productionApi.refreshVideo(projectId).finally(() => {
        videoRead.current = null;
        if (alive.current) setReadingVideo(false);
      });
    }
    return videoRead.current;
  }
  useEffect(() => {
    if (!active || ![5, 6].includes(step) || !edit || quickOpen || submissionBlocked) return;
    let cancelled = false;
    void readExternalVideo().then(async value => { if (value.changed && !cancelled && alive.current) await refresh(true); }).catch(failure => { if (!cancelled) fail(failure); });
    return () => { cancelled = true; };
  }, [active, step, projectId, quickOpen, submissionBlocked]);
  useEffect(() => {
    if (!active || step !== 7 || !edit || !cover || !coverValid || form.metadataDirty || metadataMismatch) { setPublishInput(null); return; }
    let cancelled = false; setPublishError(""); setPublishInput(null);
    void (async () => {
      const updated = await readExternalVideo();
      if (cancelled || !alive.current) return;
      if (updated.changed) { await refresh(true); return; }
      const value = await productionApi.publishInput(projectId);
      if (!cancelled && alive.current) setPublishInput(value);
    })().catch(failure => { if (!cancelled && alive.current) { setPublishError(errorText(failure)); if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure); } });
    return () => { cancelled = true; };
  }, [active, step, projectId, publishSignature, publishTick, coverValid, form.metadataDirty, metadataMismatch, onAuthError]);
  const aspectLocked = sourceRun?.control_mode === "automatic" || blocked || generating || submissionBlocked || readingVideo
    || Object.values(form.editBatchRequestsBySource || {}).some(Boolean) || Object.values(form.editEffectRequestsBySource || {}).some(Boolean)
    || Boolean(form.requests.avatar || form.requests.edit);
  useEffect(() => {
    // A choice made on the manuscript page also reconciles this revision's saved selections.
    if (active && !aspectLocked && props.taskAspect && props.taskAspect !== draft.value.videoAspect) {
      void changeAspect(props.taskAspect, true);
    }
  }, [active, aspectLocked, props.taskAspect, draft.value.videoAspect, projectId]);
  const stepProps = { context, form, change, blocked: blocked || generating || submissionBlocked || readingVideo, result, selectedId: selectedCurrent?.id, onSelect: selectJob, onRun: runJob, onImport: (kind: ImportKind) => { setImportAudioPurpose("emotion"); setImportKind(kind); }, onImportAudio: () => { setImportAudioPurpose("driving"); setImportKind("reference_audio"); }, active: active && !quickOpen, onAuthError, onOpenSettings, onAssetsChanged: async () => { await refresh(); if (alive.current) setNotice(""); }, pendingRequestIds: pendingCloud.map(([, request]) => request!.id) };
  // The requested-run reader is inactive on ordinary project navigation. A
  // mutation reply must not pin that inactive reader over live project polling.
  const requestedRunId = props.executionLocation?.run_id;
  const displayedExecution = requestedRunId
    ? (requestedExecution.execution?.id === requestedRunId ? requestedExecution.execution : null)
    : execution.execution;
  const completedGeneration = displayedExecution?.id === execution.execution?.id
    && displayedExecution?.schema_version === 2 && displayedExecution.goal === "generate_only"
    && displayedExecution.goal_completed && displayedExecution.status === "completed";
  const taskIdentity = workflowTaskIdentity(displayedExecution, context.creation?.title || context.workspace.metadata.title);
  const identityKey = JSON.stringify(taskIdentity);
  useEffect(() => { if (active) props.onTaskIdentity?.(taskIdentity); }, [active, identityKey, props.onTaskIdentity]);
  const resultFirst = Boolean(step === 6 && displayedExecution?.goal_completed);
  const existingResultReady = Boolean(completedGeneration && coverValid && metadataReady && !metadataMismatch
    && !form.metadataDirty && !blocked && !submissionBlocked && !readError);
  function navigateExecution(target: TaskTarget) {
    if (target.source !== "projects" && target.source !== "production" || target.step && target.step <= 2) { props.onNavigateTask?.(target); return; }
    if (target.workflow_action === "resume") setQuickOpen(true);
    if (props.onNavigateTask) props.onNavigateTask(target);
    else if (target.step && target.step >= 3) props.onStepChange?.(target.step as ProductionStep);
  }
  const executionProgress = displayedExecution && <WorkflowExecutionProgress jobs={context.jobs} active={active} compact={displayedExecution.control_mode === "manual"} execution={displayedExecution} onNavigate={navigateExecution} focusChildId={props.executionLocation?.child_id} focusStep={props.executionLocation?.step} onUpdated={value => {
      execution.refresh();
      if (value.id === execution.execution?.id) execution.setExecution(value);
      if (requestedRunId === value.id) { requestedExecution.setExecution(value); requestedExecution.refresh(); }
    }} onAuthError={onAuthError} />;
  return <div className="pd-studio" data-production-step={step}>
    {legacyQuickReady && <div className="pd-inline-actions" aria-label="选择制作方式"><button type="button" className={quickOpen ? "pd-primary" : "pd-secondary"} aria-pressed={quickOpen} onClick={() => setQuickOpen(true)}>一键成片</button><button type="button" className={!quickOpen ? "pd-primary" : "pd-secondary"} aria-pressed={!quickOpen} onClick={() => void openManual()}>逐步制作</button></div>}
    {execution.error && <div className="pd-alert" role="status">{execution.error}<button type="button" className="pd-text-button" onClick={execution.refresh}>重试</button></div>}
    {!resultFirst && executionProgress}
    {!quickOpen && cloudRecoveryPending && <div className="pd-alert warning" role="status" aria-label="云端任务待核对">当前内容有云端制作任务待核对或取回，新的生成已暂停，避免重复提交或扣费。<button type="button" className="pd-text-button" onClick={openRecovery}>查看待核对任务</button></div>}
    {!quickOpen && !cloudRecoveryPending && recoveryCandidates.length > 0 && <div className="pd-alert warning"><span>原视频未完成，稿件、配音和成功片段已保留。</span><button type="button" className="pd-secondary" onClick={openRecovery}>继续原视频任务</button></div>}
    {legacyQuickReady && !quickOpen && legacyRunBusy && !cloudRecoveryPending && <div className="pd-alert" role="status" aria-label="一键成片状态">{quickRun?.status === "waiting_confirmation" ? "一键成片正在等待确认，逐步制作的新提交已暂停。" : quickRun?.status === "running" ? "一键成片正在处理当前内容，逐步制作的新提交已暂停。" : "一键成片中已提交的任务仍在处理或待核对，新的提交已暂停。"}<button type="button" className="pd-text-button" onClick={() => setQuickOpen(true)}>查看制作进度</button></div>}
    {legacyQuickReady && <div hidden={!quickOpen}><QuickProduction initialRunId={props.executionLocation?.run_id} userId={userId} projectId={projectId} active={active} visible={quickOpen} context={context} currentOptions={presetOptionsFromDraft(form, true, context.assets.some(asset => asset.id === form.avatarId && asset.kind === "avatar_image"))} disabled={draftBlocked || Boolean(readError)} onConfigureOptions={configureQuick} onApplyPreset={applyQuickPreset} onRunChange={setQuickRun} onRefresh={refresh} onAuthError={onAuthError} onOpenSettings={onOpenSettings} onManual={target => void openManual(target)} /></div>}
    <div hidden={quickOpen || Boolean(displayedExecution?.control_mode === "automatic" && !displayedExecution.goal_completed && !["completed", "succeeded", "cancelled", "stale"].includes(displayedExecution.status))}><fieldset disabled={automaticLocked || readingVideo} style={{ border: 0, padding: 0, margin: 0, minWidth: 0 }}>
    {[5, 6].includes(step) && edit && <div className="pd-inline-actions"><button type="button" className="pd-secondary" disabled={Boolean(busy || submissionBlocked || readingVideo)} onClick={() => void execute("refresh-video", async () => { const updated = await readExternalVideo(); await refresh(true); setNotice(updated.changed ? "已读取修改后的视频。" : "视频已是当前版本。"); })}>重新读取视频</button></div>}
    <AsyncTaskNotice label={pendingCloud.length ? `有 ${pendingCloud.length} 项制作提交待核对` : error || readError ? "制作任务需要关注" : readingVideo ? "正在检查视频文件…" : ["conflict", "error"].includes(draft.status.state) ? "制作草稿需要重新读取" : "制作任务提示"}
      scopeKey={`${userId}:${projectId}`} active={active && !quickOpen && Boolean(pendingCloud.length || error || readError || notice || readingVideo || ["conflict", "error"].includes(draft.status.state))}>
      {(error || readError) && <p className="pd-error-text">{error || readError}<button type="button" className="pd-text-button" onClick={() => { setError(""); void refresh().catch(fail); }}>重新读取</button></p>}
      {readingVideo && <p>正在检查视频文件，请稍候…</p>}
      {notice && <p>{notice}</p>}
      {pendingCloud.map(([kind, request]) => <div className="pd-alert warning" key={kind}><span>{jobNames[kind as ProductionKind]}原提交尚未确认，已暂停新的生成。{request?.payload?.options.accepted_points != null ? `原确认 ${request.payload.options.accepted_points} 积分。` : ""}</span><button type="button" className="pd-secondary" disabled={Boolean(busy || authStopped.current || draft.status.state === "conflict")} onClick={() => recoverRequest(kind as ProductionKind)}>核对并恢复原提交</button></div>)}
      {["conflict", "error"].includes(draft.status.state) && <p className="pd-error-text">{draft.status.message}<button type="button" className="pd-text-button" onClick={() => void confirm({ title: "重新载入本机草稿？", message: "当前未保存输入将被替换，请先复制需要保留的内容。", confirmLabel: "重新载入", cancelLabel: "继续编辑" }).then(ok => { if (ok) draft.reload(); })}>重新载入</button></p>}
    </AsyncTaskNotice>
    {!context.creation?.approved && <div className="pd-alert warning" role="alert">当前稿件尚未确认。请返回改写文案，确认最新版本后继续。</div>}
    {settingsChanged && <div className="pd-alert warning" role="status">当前设置已有修改，请重新生成并选用结果。旧结果仍可从历史记录查看。</div>}
    {step <= 5 && !quickOpen && (step === 3 || !selectedAspect) && <VideoAspectChoice value={selectedAspect} disabled={aspectLocked} onChange={changeAspect} />}
    {step === 4 && selectedAspect && <p className="tb-context">成片比例 · {aspectName(selectedAspect)} <button type="button" className="pd-text-button" disabled={aspectLocked} onClick={()=>setEditingAspect(selectedAspect)}>修改</button></p>}
    {active && editingAspect && <ProductionModal title="修改成片比例" onClose={()=>setEditingAspect(null)}>
      <VideoAspectChoice value={editingAspect} disabled={aspectLocked} onChange={setEditingAspect} />
      <p>修改后只需重新选择与新比例不匹配的形象或剪辑模板。已有稿件、配音和成片将保留。</p>
      <div className="pd-inline-actions"><button type="button" className="pd-secondary" onClick={()=>setEditingAspect(null)}>保留原比例</button>
        <button type="button" className="pd-primary" disabled={aspectLocked || selectedAspect === editingAspect} onClick={()=>void changeAspect(editingAspect,true)}>确认修改</button></div>
    </ProductionModal>}
    {step === 3 && <><NarrationStep {...stepProps} />{chooseArticlePictures && <label className="pd-inline-actions">
      <input type="checkbox" checked={form.articlePicturesOnly === true} disabled={stepProps.blocked}
        onChange={event => change("articlePicturesOnly", event.target.checked)} />
      用配音和原文图片剪辑（无数字人）
    </label>}</>}
    {step === 4 && noPresenter && <p>本次为无数字人模式，请前往剪辑制作画面。</p>}
    {step === 4 && !noPresenter && <AvatarStep {...stepProps} narration={narrationValid ? narration : undefined} />}
    {step === 5 && !noPresenter && selectedAspect && avatar?.output?.width && avatar.output.height && pictureAspect(avatar.output.width,avatar.output.height) !== selectedAspect
      ? <p className="pd-alert warning" role="status">已有的人物视频与本次成片比例不同。可以修改成片比例，或回到形象步骤选用匹配的视频；原配音仍可使用。</p> : null}
    {step === 5 && <EditingStep onEditAspect={aspectLocked || !selectedAspect ? undefined : () => setEditingAspect(selectedAspect)} userId={userId} navigationTarget={props.executionLocation} {...stepProps} effectsBlocked={blocked || submissionBlocked || readingVideo} effectsRecoveryBlocked={draftBlocked || submissionBlocked || readingVideo} onRefresh={async () => { await refresh(); }} source={(noPresenter ? narrationValid : avatarValid) ? editSource : undefined} captionsJob={latest("captions")} onApplyCaptions={job => void applyCaptions(job)} onAuthError={onAuthError} onUseCatalog={async item => {
      let result: { asset: { id: string; name: string } };
      try {
        result = await api<{ asset: { id: string; name: string } }>(`/material-catalog/items/${encodeURIComponent(item.id)}/use`, {
          method: "POST", body: JSON.stringify({ expected_version: item.version }),
          signal: AbortSignal.timeout(420000),
        });
      } catch (reason) {
        if (reason instanceof ApiError && reason.status === 0) {
          await refresh(true).catch(() => {});
          throw new Error("复制状态未确认，请先查看本项目的已导入素材，避免重复加入。", { cause: reason });
        }
        throw reason;
      }
      await refresh(true);
      setNotice(`${result.asset.name}已加入当前剪辑素材。`);
      return result.asset.id;
    }} />}
    {step === 6 && <TitleCoverWorkspace existingResultReady={existingResultReady} onOpenSettings={onOpenSettings} context={context} userId={userId} active={active && !quickOpen} onAuthError={onAuthError} onState={setTitleCoverState} onRefresh={refresh} onChanged={metadata => { draft.update(previous => stableSignature(previous.metadata) === stableSignature(metadata) && stableSignature(previous.metadataBase) === stableSignature(metadata) ? previous : ({ ...previous, metadata, metadataBase: metadata, metadataDirty: false })); }} onContinue={() => props.onStepChange?.(7)} />}
    {resultFirst && <details className="workflow-completed-record"><summary>制作记录 · 已完成</summary>{executionProgress}</details>}
    {step === 7 && <div className="pd-publish-workspace">{publishBatchId && <div className="pd-inline-actions"><button type="button" className="pd-secondary" onClick={() => setPublishBatchId("")}>返回发布准备</button></div>}{publishBatchId ? <PublishStudio active={active} userId={userId} mode="history" initialBatchId={publishBatchId} onBack={() => setPublishBatchId("")} onSubmitted={setPublishBatchId} onAuthError={onAuthError} onSettings={props.onOpenPublishSettings || onOpenSettings} /> : publishInput ? <PublishStudio workflowRunId={displayedExecution?.control_mode === "manual" || completedGeneration ? displayedExecution?.id : undefined} active={active} userId={userId} mode="prepare" job={publishInput.media_job} initialMetadata={{ title: publishInput.title, body: publishInput.body, tags: publishInput.tags, coverDataUrl: publishInput.cover_data_url, sourceKey: publishSignature, channelCovers: publishInput.channel_covers, channelCoverVariants: publishInput.channel_cover_variants, channels: publishInput.channels, channelMetadata: publishInput.channel_metadata, copySource: publishInput.copy_source }} onBack={() => { setPublishInput(null); setPublishTick(value => value + 1); }} onSubmitted={setPublishBatchId} onAuthError={onAuthError} onSettings={props.onOpenPublishSettings || onOpenSettings} /> : <section className="pd-panel"><h3>发布准备</h3><p className="pd-muted">{publishError || !edit || !cover ? publishError || "请先选用剪辑成片和封面。" : form.metadataDirty ? "请返回标题封面页，点击下一步保存当前文案。" : metadataMismatch ? "服务中有新的标题文案，请返回标题封面页核对并载入。" : !coverValid ? "上游设置已变化，请返回对应步骤重新生成有效结果。" : "正在读取发布素材与文案…"}</p><button type="button" className="pd-secondary" onClick={() => setPublishTick(value => value + 1)}>重新读取</button></section>}</div>}
    {step !== 7 && step !== 6 && step !== 5 && <JobHistory jobs={context.jobs.filter(job => job.kind === currentKind)} selected={context.workspace.selected} blocked={Boolean(busy || submissionBlocked || authStopped.current || draft.status.state === "conflict")} onSelect={selectJob} onCancel={job => void execute("cancel", async () => { await productionApi.cancel(job.id); await refresh(); })} />}
    </fieldset>
    {active && recoveryOpen && <ProductionModal title="待核对的云端制作任务" onClose={() => setRecoveryOpen(false)} wide><p>核对会查询原云端任务并取回已有结果，不会重新生成或扣费。未完成部分可在确认费用后沿用原任务继续。</p>{recoveryJobs.map(job => <div key={job.id}><JobHistory expanded jobs={[job]} selected={context.workspace.selected} blocked onSelect={selectJob} onCancel={() => {}} /><CloudRecoveryActions job={job} userId={userId} disabled={Boolean(busy || readError || authStopped.current)} onUpdated={() => refresh(true)} /></div>)}{!cloudRecoveryPending && <p role="status">{recoveryJobs.some(job => job.cloud_recovery?.can_continue) ? "原任务已核对完成。可继续未完成部分，已有稿件和配音保留。" : "原任务已核对完成，请关闭此窗口查看最新结果。"}</p>}<button type="button" className="pd-secondary" disabled={Boolean(busy)} onClick={() => void execute("refresh-recovery", async () => { setRecoveryError(""); try { for (const job of recoveryJobs) if (["failed", "reconciliation_required"].includes(job.status)) await productionApi.recover(job.id); } catch (failure) { setRecoveryError(errorText(failure)); } finally { await refresh(true); } })}>刷新任务状态</button>{recoveryError && <p className="pd-error-text" role="alert">{recoveryError}</p>}</ProductionModal>}
    {active && historyOpen && <ProductionModal title="项目制作记录" onClose={() => setHistoryOpen(false)} wide><JobHistory expanded jobs={context.jobs} selected={context.workspace.selected} blocked={Boolean(busy || submissionBlocked || authStopped.current || draft.status.state === "conflict")} onSelect={selectJob} onCancel={job => void execute("cancel", async () => { await productionApi.cancel(job.id); await refresh(); })} /></ProductionModal>}
    {active && importKind && <AssetImportDialog kind={importKind} label={importKind === "reference_audio" ? importAudioPurpose === "driving" ? "配音" : "情绪参考" : undefined} onClose={() => setImportKind(null)} onAuthError={onAuthError} onImported={async asset => { await refresh(); if (asset.kind === "voice") change("voiceId", asset.id); if (asset.kind === "reference_audio") { if (importAudioPurpose === "driving") change("sourceAudioAssetId", asset.id); else change("speechSettings", { ...formRef.current.speechSettings, emotion_audio_asset_id: asset.id }); } if (asset.kind === "avatar" || asset.kind === "avatar_image") change("avatarId", asset.id); if (asset.kind === "bgm") change("bgmId", asset.id); if (asset.kind === "image" && step === 6) change("backgroundId", asset.id); setNotice(`${asset.name}已导入。`); }} />}
    </div>
  </div>;
}
