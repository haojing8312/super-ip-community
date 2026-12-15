import ArticlePictures, { articleTemplate } from "./ArticlePictures";
import { useTemplateLibrary } from "./useTemplateLibrary";
import { latestTemplateSelections } from "./template-library-selection";
import { PersonalTemplateImport } from "./PersonalTemplateImport";
import TemplateInputs from "./TemplateInputs";
import TaskProgressStatus from "./TaskProgressStatus";
import OpenFilmProject from "./OpenFilmProject";
import OpenTaskCenter from './OpenTaskCenter';
import { FileDownloadLink } from "./LocalFileActions";
import { templateNeedsPreparation } from "./template-browser-model";
import TemplateBrowser, { templateMismatch } from "./TemplateBrowser";
import { pauseOtherVideoPreviews } from "./media-playback";
import { ReadFeedback, useReadFeedback } from "./resource-read-state";
import { useConfirmDialog } from "./ConfirmDialog";
import { useTaskSpeechFees } from './task-speech-fees';
import { isAuthenticationError, isCancelled } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import LinkedMaterials from "./LinkedMaterials";
import { useCallback, useEffect, useRef, useState } from "react";
import MediaPreview from "./MediaPreview";
import EditVideoComparison from "./EditVideoComparison";
import { api, ApiError } from "./api";
import TaskNumber from "./TaskNumber";
import EditTaskSupport from "./EditTaskSupport";
import { editEffectsApi, type EditEffect } from "./edit-effects-api";
import { editingDurationExceeded, legacyEffectIds, historicalEffectName, isEffectId, maxEffectSelections, type EffectsAdapter, type EffectVersion, type EffectBatch as EditBatch, type EffectBatchInput as EditBatchInput, type EffectJobInput } from "./edit-effects-types";
import { ProductionModal } from "./production/common";
import "./production/edit-effects.css";
import type { WorkflowLocation } from "./task-records";

type Props = { navigationTarget?: WorkflowLocation | null; adapter: EffectsAdapter; blocked: boolean; active?: boolean; onRefresh?: () => void | Promise<void>; onAuthError: (error: unknown) => void };
const jobRunning = (job: EffectVersion) => ["queued", "running"].includes(job.status);
const jobStatuses: Record<string, string> = { queued: "等待处理", running: "正在处理", succeeded: "已完成", failed: "失败", cancelled: "已取消", interrupted: "已中断", needs_input: "待核对", reconciliation_required: "待管理员核对" };
const activeBatch = (batch: EditBatch) => ["queued", "running"].includes(batch.status);
const effectOf = (job: EffectVersion) => String(job.effect_id || job.inputs.options?.effect_id || (job.output as { effect_id?: string } | null)?.effect_id || "");
const versionLabel = (job: EffectVersion) => job.output?.engine === "openfilm" ? `微调版 · ${job.effect_version}` : job.effect_version ? `第 ${job.effect_version} 版` : "历史版本";
const message = (error: unknown) => error instanceof Error ? error.message : "操作未完成，请重试。";
const longEditOf = (job: EffectVersion) => {
  const value = job.agent_edit?.long_edit || job.output?.long_edit;
  return value?.schema === 1 && Array.isArray(value.segments) ? value : undefined;
};
const resumable = (job: EffectVersion) => !job.editing_retired && ["failed", "interrupted", "cancelled"].includes(job.status) && job.can_resume === true;
const clock = (seconds: number) => `${Math.floor(Math.max(0, seconds) / 60).toString().padStart(2, "0")}:${Math.floor(Math.max(0, seconds) % 60).toString().padStart(2, "0")}`;
const effectAvailabilityMessage = (value?: string) => value && !/阿杜|video-talkcraft|adu-motion-video|原生样片|仅支持查看样片|样片尚未准备/i.test(value)
  ? value : "此效果暂不可用，请到环境中心检查剪辑组件。";

type EditIssue = string | { code?: string; message?: string } | null | undefined;
const legacyConnectionError = "剪辑工具未能连接到 CodeBuddy";
function connectionFailure(error: EditIssue) {
  if (typeof error === "string") return error.includes(legacyConnectionError);
  if (!error) return false;
  return error.code === "studio_tools_timeout" || error.code === "studio_tools_unavailable" ||
    (error.code === "harness_environment" && Boolean(error.message?.includes(legacyConnectionError)));
}

function resumeMessage(error: EditIssue) {
  const text = typeof error === "string" ? error : error?.message;
  if (text?.includes(legacyConnectionError) && connectionFailure(error)) {
    return "上次剪辑工具未能连接。已完成的片段已保留，可以先检测连接。";
  }
  return text;
}

function ResumeEdit({ job, disabled, onResume, busy = false }: {
  job: EffectVersion; disabled?: boolean; onResume: () => void; busy?: boolean;
}) {
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{ connected: boolean; message: string }>();
  const needsCheck = connectionFailure(job.error) || longEditOf(job)?.segments.some(s => connectionFailure(s.error));
  async function check() {
    setChecking(true);
    try {
      setResult(await api<{ connected: boolean; message: string }>("/local-agent/edit-connection", {
        method: "POST", signal: AbortSignal.timeout(120_000),
      }));
    } catch (error) {
      setResult({ connected: false, message: message(error) });
    } finally { setChecking(false); }
  }
  return <>
    {needsCheck && result && <span role="status">{result.message}</span>}
    {needsCheck && !result?.connected
      ? <button type="button" className="pd-secondary" disabled={disabled || checking} onClick={() => void check()}>{checking ? "正在检测连接…" : "检测剪辑连接"}</button>
      : <button type="button" className="pd-secondary" disabled={disabled} onClick={onResume}>{busy ? "正在继续…" : "继续剪辑"}</button>}
    {needsCheck && result?.connected === false && <button type="button" className="pd-text-button" disabled={disabled || checking} onClick={onResume}>直接尝试继续剪辑</button>}
  </>;
}

function LongEditDetails({ job, onModifySegment, focusSegmentId, onResume, resumeDisabled }: { job: EffectVersion; onModifySegment?: (start: number, end: number) => void; focusSegmentId?: string; onResume?: () => void; resumeDisabled?: boolean }) {
  const plan = longEditOf(job);
  if (!plan) return null;
  const issueIndex = resumable(job) ? plan.segments.findIndex(segment => segment.status === "failed" || segment.error) : -1;
  const issue = issueIndex >= 0 ? plan.segments[issueIndex] : undefined;
  const statuses: Record<string, string> = { pending: "等待处理", queued: "等待处理", running: "正在剪辑", rendering: "正在剪辑", succeeded: "已完成", ready: "已完成", failed: "未完成", interrupted: "已中断", cancelled: "已停止" };
  return <details className="ee-long-progress" aria-label="分段剪辑进度" open={Boolean(focusSegmentId) || resumable(job) || undefined}>
    <summary>{plan.total_segments > 0 ? `已完成 ${plan.completed_segments} / ${plan.total_segments} 段${plan.failed_segments > 0 ? ` · ${plan.failed_segments} 段未完成` : ""}` : "正在安排剪辑片段"}</summary>
    {issue && <p className="ee-long-error"><strong>第 {issueIndex + 1} 段（{clock(issue.start)}–{clock(issue.end)}）</strong><span>{resumeMessage(issue.error) || "这段尚未完成，可继续剪辑。"}</span></p>}
    <ol>{plan.segments.map((segment, index) => <li key={segment.id} data-segment-id={segment.id} tabIndex={segment.id === focusSegmentId ? -1 : undefined}>
      <div><strong>第 {index + 1} 段</strong><time>{clock(segment.start)}–{clock(segment.end)}</time><span>{statuses[segment.status] || "等待处理"}</span></div>
      {onModifySegment && ["succeeded", "ready"].includes(segment.status) && (segment.project_unavailable
        ? <span>原编辑工程暂不可用，这段视频仍可使用。</span>
        : <button type="button" className="pd-text-button" onClick={() => onModifySegment(segment.start, segment.end)}>修改这一段</button>)}
      {segment.id === focusSegmentId && !["succeeded", "ready"].includes(segment.status) && resumable(job) && onResume && <ResumeEdit key={job.updated_at} job={job} disabled={resumeDisabled} onResume={onResume} />}
      {["running", "rendering", "queued"].includes(segment.status) && <progress max={100} value={Math.min(100, Math.max(0, segment.progress || 0))} aria-label={`第 ${index + 1} 段进度`} />}
      {segment.error && index !== issueIndex && <p>{resumeMessage(segment.error)}</p>}
    </li>)}</ol>
    {resumable(job) && <p>已完成的片段会保留，继续后处理尚未完成的部分。</p>}
  </details>;
}

function definitiveRejection(error: unknown) {
  if (error instanceof ApiError && error.status === 409 && error.code === "edit_already_active") return true;
  return error instanceof ApiError && ([400, 401, 403, 404, 422].includes(error.status)
    || error.status === 409 && ["edit_effect_unavailable", "edit_effect_sample_unavailable", "edit_effect_revision_unavailable", "effect_unavailable", "effect_changed", "source_not_current", "source_unavailable", "input_changed", "revision_not_approved", "talkcraft_unavailable", "edit_method_unavailable", "recovery_required", "idempotency_conflict", "version_conflict", "stale_input", "invalid_edit_reference", "edit_project_unavailable", "video_too_long", "asset_changed", "adu_edit_unsupported", "adu_edit_no_change", "adu_subtitle_options", "material_not_ready", "material_changed", "material_missing", "invalid_materials"].includes(error.code));
}

function ResultReview({ job }: { job: EffectVersion }) {
  if (job.status !== "succeeded") return null;
  const notes = Array.isArray(job.output?.review_notes) ? job.output.review_notes : [];
  const messages = [...new Set(notes.flatMap(note => typeof note?.message === "string" && note.message.trim() ? [note.message.trim()] : []))];
  const hasReport = Boolean(job.report_url);
  if (!messages.length && !hasReport) return null;
  return <aside aria-label="视频提示与检查" style={{ display: "grid", gap: 10, padding: 13 }}>
    {messages.map(text => <p className="ee-notice" key={text}>{text}</p>)}
    {hasReport && <a className="pd-text-button" href={job.report_url} target="_blank" rel="noreferrer">查看成片检查</a>}
  </aside>;
}

// Remount on source changes so previews, dialogs and pending responses cannot cross videos.
export default function EditEffectsWorkspace(props: Props) {
  return <EffectWorkspace key={`${props.adapter.preferencesKey || ""}:${props.adapter.key}`} {...props} />;
}

function EffectWorkspace({ adapter, blocked, active = true, onRefresh, onAuthError, navigationTarget }: Props) {
  const confirmTaskFee = useTaskSpeechFees(active);
  const confirm = useConfirmDialog(active);
  const feeInput = (requestId: string) => ({ scope: adapter.feeScope, source_id: adapter.feeScope === 'production' ? adapter.sourceId : adapter.projectId,
    request_id: requestId, operations: ['speech_transcribe', 'speech_align'] as ('speech_transcribe' | 'speech_align')[],
    ...(adapter.feeScope === 'ai-edit' ? { expected_version: Number(adapter.sourceId) } : {}) });
  const region = useRef<HTMLElement>(null);
  const focusedLocation = useRef("");
  useEffect(() => { focusedLocation.current = ""; }, [navigationTarget]);
  const { sourceId, projectId, ready, draft } = adapter;
  const source = adapter.hasSource;
  const templates = useTemplateLibrary(adapter.preferencesKey || "", active, onAuthError);
  const reads = useReadFeedback(adapter.key, active, () => reloadRecords());
  const [operationError, setOperationError] = useScopedError();
  const readFailure = (error: unknown) => { if (isAuthenticationError(error)) latest.current.onAuthError(error); };
  const [catalog, setCatalog] = useState<EditEffect[]>([]);
  const [syncingTemplates, setSyncingTemplates] = useState(false);
  const [preparationErrors, setPreparationErrors] = useState<Record<string, string>>({});
  const [loaded, setLoaded] = useState(false);
  const [catalogError, setCatalogError] = useScopedError();
  const [batches, setBatches] = useState<EditBatch[]>([]);
  const [recordsLoaded, setRecordsLoaded] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useFeedbackNotice(active);
  const [materialsReady, setMaterialsReady] = useState(true);
  const [working, setWorking] = useState<string[]>([]);
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [comparing, setComparing] = useState(false);
  const [modify, setModify] = useState<EffectVersion>();
  const [instruction, setInstruction] = useState("");
  const [rangeStart, setRangeStart] = useState("");
  const [rangeEnd, setRangeEnd] = useState("");
  const [search, setSearch] = useState("");
  const [view, setView] = useState<'templates'|'progress'>('templates');
  const [showHistory, setShowHistory] = useState(false);
  const initialView = useRef(false);

  const [adopted, setAdopted] = useState(adapter.selectedId);
  const live = useRef(true);
  const submittingRef = useRef(false);
  const workingRef = useRef(new Set<string>());
  const videos = useRef(new Set<HTMLVideoElement>());
  const latest = useRef({ adapter, onRefresh, onAuthError });
  latest.current = { adapter, onRefresh, onAuthError };
  const pending = draft.pending;
  const pendingJob = draft.pendingJob;
  const single = adapter.selectionMode === "single";
  const chosen = draft.effectIds;
  const nativeSample = (effect: EditEffect) => effect.family === "adu" || effect.family === "video-talkcraft";
  const mismatch = (effect: EditEffect) => templateMismatch(effect, adapter.presenterMode, adapter.sourceDuration, adapter.sourceAspect);
  const methodReady = (id: string) => {
    const effect = catalog.find(item => item.id === id);
    // Catalog readiness already checks each remote template's actual runtime.
    // The generic templates capability describes the older 84-second route.
    if (effect?.family === "remote") return effect.available && !mismatch(effect);
    const capability = adapter.methodReadiness?.[id.startsWith("adu-") ? "adu" : "templates"];
    return (capability?.available ?? ready) && (effect ? !mismatch(effect) : !editingDurationExceeded(adapter.sourceDuration, capability));
  };
  const playableSample = (effect: EditEffect) => Boolean(effect.preview_url && (!nativeSample(effect) || effect.sample_kind === "native"));
  const inPicker = (effect: EditEffect) => (!adapter.articlePicturesOnly || articleTemplate(effect)) &&
    effect.catalog_ready !== false && (effect.imported || playableSample(effect))
    && (effect.catalog_ready === true || !(effect.capabilities?.revise === false && effect.capabilities?.retry === false));
  const pickerCatalog = catalog.filter(inPicker);
  const availableEffect = (effect: EditEffect) => inPicker(effect) && effect.available && methodReady(effect.id);
  const visibleSelection = chosen.filter(id => pickerCatalog.some(effect => effect.id === id));
  // A pending request owns its original template list, including older multi-template batches.
  const selected = single && !pending && !pendingJob
    ? visibleSelection.filter(id => pickerCatalog.some(effect => effect.id === id && !mismatch(effect))).slice(-1)
    : visibleSelection;
  const requiredImages = draft.requiredArticleImages || [];
  const article = adapter.articleShort;
  const pictureEffect = pickerCatalog.find(articleTemplate);
  const pictureMode = adapter.presenterMode === "narration" && adapter.sourceAspect === "landscape";
  const pictureMismatch = !pictureMode ? "请先选择无数字人配音和 16:9 横屏。" : !pictureEffect
    ? "当前没有匹配的模板，请检查模板更新。" : mismatch(pictureEffect);
  const articleReady = Boolean(article && !pictureMismatch && pictureEffect && selected.length === 1 && selected[0] === pictureEffect.id);
  const currentImageIds = new Set(article?.images.map(image => image.id));
  const requiredPictureIssue = requiredImages.length > 0 && (!articleReady ||
    requiredImages.some(id => !currentImageIds.has(id)));
  const selectionReady = selected.every(id => pickerCatalog.some(effect => effect.id === id && availableEffect(effect)));
  const selectionIssues = source ? selected.flatMap(id=>{const item=catalog.find(item=>item.id===id);const reason=item?mismatch(item):'';return reason?[`${item!.name}：${reason}`]:[];}) : [];
  const unavailableSelections = source ? catalog.filter(effect => selected.includes(effect.id) && !mismatch(effect) && !availableEffect(effect)) : [];

  const unavailableReason = (effect: EditEffect) => preparationErrors[effect.id] || effect.reason
    || (templateNeedsPreparation(effect) ? "首次使用需要准备此模板。" : "")
    || adapter.methodReadiness?.[effect.family === "adu" ? "adu" : "templates"]?.message
    || "此模板暂不可用，请检查剪辑环境后重新检查。";
  const preparationAttempts = useRef(new Set<string>());
  const effectName = (id: string) => historicalEffectName(id, catalog.find(effect => effect.id === id)?.name);
  const jobName = (job: EffectVersion) => job.output?.engine === "external_edit" ? "外部剪辑版本" : effectName(effectOf(job));
  const canRevise = (job: EffectVersion) => catalog.some(effect => effect.id === effectOf(job) && availableEffect(effect) && effect.capabilities?.revise);
  const canOpenRevision = (job: EffectVersion) => !job.editing_retired && job.status === "succeeded" && isEffectId(effectOf(job)) && canRevise(job) && !job.stale && source && ready && !blocked && !submitting && !pending && !pendingJob && !working.includes(job.id);
  const openRevision = (job: EffectVersion, segment?: { start: number; end: number }) => {
    if (!canOpenRevision(job)) return;
    setModify(job); setInstruction("");
    // Preserve the exact stored boundaries; rounding can include a neighbour.
    setRangeStart(segment ? String(segment.start) : "");
    setRangeEnd(segment ? String(segment.end) : "");
  };
  const retryAllowed = (job: EffectVersion) => catalog.find(effect => effect.id === effectOf(job))?.capabilities?.retry ?? (legacyEffectIds.includes(effectOf(job)) || !effectOf(job));
  const canRetry = (job: EffectVersion) => !job.editing_retired && methodReady(effectOf(job)) && retryAllowed(job);
  // A saved task may need no new ASR. Its server checks the retained timing and
  // actual editor dependencies; new edits still use the full readiness gate.
  const canContinue = (job: EffectVersion) => !job.editing_retired && Boolean(adapter.resume) && resumable(job) && (job.can_resume === true || retryAllowed(job))
    && (!job.stale || job.can_resume_original === true) && !(adapter.resumeBlocked ?? blocked) && !submitting && !pending && !pendingJob && !working.includes(job.id);
  const [createdJobs, setCreatedJobs] = useState<EffectVersion[]>([]);
  const jobs = new Map<string, EffectVersion>();
  for (const item of [...createdJobs, ...batches.flatMap(batch => batch.jobs), ...adapter.jobs]) {
    if (item.project_id !== projectId || !adapter.includeSourceHistory && item.source_job_id !== sourceId) continue;
    const job = item.source_job_id !== sourceId ? { ...item, stale: true } : item;
    if (!jobs.has(job.id) || job.updated_at >= jobs.get(job.id)!.updated_at) jobs.set(job.id, job);
  }
  const versions = [...jobs.values()].sort((a, b) => b.created_at.localeCompare(a.created_at) || effectOf(a).localeCompare(effectOf(b)));
  const overlappingJobs = versions.filter(job => selected.includes(effectOf(job)) && ["queued", "running", "submitting", "reconciliation_required"].includes(job.status));
  const overlappingBatch = batches.some(batch => batch.source_job_id === sourceId && batch.status !== "cancelled"
    && batch.effect_ids.some(id => selected.includes(id) && (
      batch.jobs.some(job => effectOf(job) === id && ["queued", "running", "submitting", "reconciliation_required"].includes(job.status))
      || (!batch.jobs.some(job => effectOf(job) === id) && !batch.children?.some(child => child.effect_id === id && child.error)))));
  const hasOverlappingEdit = overlappingJobs.length > 0 || overlappingBatch;
  function showExistingEdit() {
    setView("progress"); setShowHistory(true);
    const target = overlappingJobs[0];
    const element = target ? Array.from(region.current?.querySelectorAll<HTMLElement>("[data-edit-job-id]") || []).find(node => node.dataset.editJobId === target.id)
      : region.current?.querySelector<HTMLElement>(".ee-results-heading");
    setSearch(""); element?.scrollIntoView({ block: "center" }); element?.focus({ preventScroll: true });
  }
  const latestBatch = [...batches].filter(batch=>batch.source_job_id===sourceId).sort((a,b)=>b.created_at.localeCompare(a.created_at))[0];
  const currentVersions = latestBatch ? versions.filter(job=>latestBatch.jobs.some(item=>item.id===job.id) || createdJobs.some(item=>item.id===job.id) || jobRunning(job)) : versions;
  const currentTotal = Math.max(currentVersions.length, latestBatch?.effect_ids.length || 0);
  const batchIncomplete = Boolean(latestBatch && (['queued','running','partial','needs_input'].includes(latestBatch.status) || latestBatch.children?.some(child=>!child.job_id) || latestBatch.errors?.length));
  const showComparison = !single || versions.filter(job => job.status === "succeeded").length > 1;
  const scopedVersions = showHistory ? versions : currentVersions;
  useEffect(()=>{
    if (!recordsLoaded || initialView.current) return;
    initialView.current=true;
    if (versions.length || batches.length || pending || pendingJob) setView('progress');
  },[recordsLoaded,versions.length,batches.length]);
  useEffect(()=>{
    if (navigationTarget?.job_id || navigationTarget?.template_id || navigationTarget?.segment_id) {setView('progress');setShowHistory(true);}
  },[navigationTarget]);
  const query = search.trim().toLowerCase();
  const visibleVersions = scopedVersions.filter(job => !query || [job.id, job.business_number, effectOf(job), jobName(job), ...batches.filter(batch => batch.jobs.some(child => child.id === job.id)).flatMap(batch => [batch.id, batch.business_number])].some(value => value?.toLowerCase().includes(query)));
  useEffect(() => {
    if (!active || view !== 'progress' || !navigationTarget || !region.current) return;
    const signature = [navigationTarget.run_id, navigationTarget.job_id, navigationTarget.template_id, navigationTarget.segment_id].join(":");
    if (focusedLocation.current === signature) return;
    const target = versions.find(job => navigationTarget.job_id ? job.id === navigationTarget.job_id : navigationTarget.template_id ? effectOf(job) === navigationTarget.template_id : false);
    if (!target) {
      const issue = navigationTarget.template_id ? Array.from(region.current.querySelectorAll<HTMLElement>("[data-edit-effect-issue]")).find(node => node.dataset.editEffectIssue === navigationTarget.template_id) : undefined;
      if (issue) { const focus = issue.querySelector<HTMLElement>("button:not(:disabled)") || issue; focus.scrollIntoView({ block: "center" }); focus.focus({ preventScroll: true }); focusedLocation.current = signature; }
      return;
    }
    if (query && !visibleVersions.some(job => job.id === target.id)) { setSearch(""); return; }
    const article = Array.from(region.current.querySelectorAll<HTMLElement>("[data-edit-job-id]")).find(node => node.dataset.editJobId === target.id);
    if (!article) return;
    const segment = navigationTarget.segment_id ? Array.from(article.querySelectorAll<HTMLElement>("[data-segment-id]")).find(node => node.dataset.segmentId === navigationTarget.segment_id) : undefined;
    const focus = segment || article.querySelector<HTMLElement>("footer button:not(:disabled)") || article;
    focus.scrollIntoView({ block: "center" }); focus.focus({ preventScroll: true }); focusedLocation.current = signature;
  }, [view, showHistory, active, navigationTarget, versions.map(job => `${job.id}:${job.updated_at}`).join("|"), batches.map(batch => `${batch.id}:${batch.status}:${batch.errors?.map(error => error.effect_id).join(",")}`).join("|"), query, blocked]);
  const compared = versions.filter(job => compareIds.includes(job.id) && job.status === "succeeded");
  const rangeRequested = Boolean(rangeStart.trim() || rangeEnd.trim());
  const range = { start: Number(rangeStart), end: Number(rangeEnd) };
  const duration = modify ? longEditOf(modify)?.source_duration || modify.output?.duration || adapter.sourceDuration : adapter.sourceDuration;
  const rangeError = !rangeRequested ? "" : !rangeStart.trim() || !rangeEnd.trim() || !Number.isFinite(range.start) || !Number.isFinite(range.end)
    ? "请填写完整且有效的开始和结束秒数。" : range.start < 0 || range.end <= range.start
      ? "结束时间应晚于开始时间，开始时间不能小于 0。" : typeof duration === "number" && Number.isFinite(duration) && duration > 0 && range.end > duration
        ? `结束时间不能超过视频时长 ${duration.toFixed(1)} 秒。` : "";

  function clearPending(requestId: string) {
    if (latest.current.adapter.draft.pending?.request_id === requestId) latest.current.adapter.updateDraft({ pending: undefined });
  }
  function accept(batch: EditBatch) {
    if (!live.current || batch.project_id !== projectId || !adapter.includeSourceHistory && batch.source_job_id !== sourceId) return;
    setBatches(current => [batch, ...current.filter(item => item.id !== batch.id)]);
    clearPending(batch.request_id);
  }
  function refresh() { if (!active || document.hidden) return; void reads.read("parent", async () => { await latest.current.onRefresh?.(); }).catch(readFailure); }
  async function reloadRecords() {
    await Promise.allSettled([loadCatalog(), reads.read("list", () => latest.current.adapter.list()).then(items => { if (live.current) { setBatches(items.filter(batch => (adapter.includeSourceHistory || batch.source_job_id === sourceId) && batch.project_id === projectId)); setRecordsLoaded(true); for (const batch of items) clearPending(batch.request_id); } }).catch(readFailure)]);
    refresh();
  }
  async function prepareTemplate(prepareId: string) {
    setSyncingTemplates(true);
    setPreparationErrors(previous => ({ ...previous, [prepareId]: "" }));
    try {
      await editEffectsApi.prepare(prepareId);
      if (live.current) await loadCatalog();
      return true;
    } catch (error) {
      if (live.current) {
        readFailure(error);
        setPreparationErrors(previous => ({ ...previous, [prepareId]: message(error) }));
        // Installation may have finished before a runtime check failed.
        // Read its current reason so a component issue cannot offer a download retry.
        if (!isAuthenticationError(error)) await loadCatalog();
      }
      return false;
    }
    finally { if (live.current) setSyncingTemplates(false); }
  }
  async function loadCatalog() {
    setCatalogError("");
    try { const response = await templates.read(); if (live.current) {
      const items = response.items.filter(item => isEffectId(item.id));
      setCatalog(items); setLoaded(true); setCatalogError("");
      const current = latest.current.adapter;
      if (!current.draft.pending && !current.draft.pendingJob) {
        const ids = latestTemplateSelections(current.draft.effectIds, items);
        if (ids.some((id,index) => id !== current.draft.effectIds[index])) current.updateDraft({effectIds:ids});
      }
    } }
    catch (error) { if (live.current && !isCancelled(error)) { readFailure(error); } }
  }
  useEffect(() => {
    if (!active || !templates.items) return;
    const items = templates.items.filter(item => isEffectId(item.id));
    setCatalog(items); setLoaded(true); setCatalogError("");
    const current = latest.current.adapter;
    if (!current.draft.pending && !current.draft.pendingJob) {
      const ids = latestTemplateSelections(current.draft.effectIds, items);
      if (ids.some((id,index) => id !== current.draft.effectIds[index])) current.updateDraft({effectIds:ids});
    }
  }, [active, templates.items]);
  useEffect(() => {
    live.current = true;
    void loadCatalog();
    void reads.read("list", () => latest.current.adapter.list()).then(items => {
      if (!live.current) return;
      const current = items.filter(batch => (adapter.includeSourceHistory || batch.source_job_id === sourceId) && batch.project_id === projectId);
      setBatches(current);
      setRecordsLoaded(true);
      for (const batch of current) clearPending(batch.request_id);
    }).catch(readFailure);
    return () => { live.current = false; for (const video of videos.current) video.pause(); };
  }, []);
  useEffect(() => { setAdopted(adapter.selectedId); }, [adapter.selectedId]);
  useEffect(() => {
    if (active) return;
    for (const video of videos.current) video.pause();
    setComparing(false); setModify(undefined);
  }, [active]);
  const activeIds = batches.filter(activeBatch).map(batch => batch.id).sort().join(",");
  useEffect(() => {
    if (!active || !activeIds) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      const results = await Promise.allSettled(activeIds.split(",").map(id => reads.read(`batch:${id}`, () => latest.current.adapter.get(id))));
      if (cancelled || !live.current) return;
      for (const result of results) {
        if (result.status === "fulfilled") accept(result.value);
        else readFailure(result.reason);
      }
      refresh();
      timer = setTimeout(() => void poll(), 3500);
    }
    timer = setTimeout(() => void poll(), 3500);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [activeIds, active]);
  function openComparison() {
    for (const video of videos.current) video.pause();
    setComparing(true);
  }
  function onlyPlay(video: HTMLVideoElement) {
    for (const other of videos.current) if (other !== video) other.pause();
  }
  const videoRef = useCallback((video: HTMLVideoElement | null) => {
    if (!video) return;
    videos.current.add(video);
    return () => { video.pause(); videos.current.delete(video); };
  }, []);
  function chooseTemplate(id: string) {
    const effect=catalog.find(item=>item.id===id);
    if (!effect || syncingTemplates || submitting || pending || pendingJob) return;
    if (selected.includes(id)) { if (!single) toggle(id); return; }
    const reason=source?mismatch(effect):'';
    if (reason) { setNotice(reason); return; }
    if (source && effect.family!=='remote' && !availableEffect(effect)) { setNotice(effectAvailabilityMessage(effect.reason)); return; }
    if (single) { adapter.updateDraft({ effectIds: [id] }); return; }
    if (selected.length>=maxEffectSelections) { setNotice(`每次最多选择 ${maxEffectSelections} 套模板。`); return; }
    toggle(id);
  }
  useEffect(()=>{
    if (!active || !source || !loaded || syncingTemplates || submitting || pending || pendingJob) return;
    const item=catalog.find(item=>selected.includes(item.id) && templateNeedsPreparation(item) && !preparationAttempts.current.has(item.id) && !mismatch(item));
    if (item) { preparationAttempts.current.add(item.id); void prepareTemplate(item.id); }
  },[active,source,loaded,syncingTemplates,submitting,pending,pendingJob,catalog,selected.join(','),adapter.presenterMode,adapter.sourceDuration,adapter.sourceAspect]);
  function toggle(id: string) {
    if (!chosen.includes(id) && selected.length >= maxEffectSelections) return;
    const next = selected.includes(id) ? selected.filter(value => value !== id) : [...selected, id];
    adapter.updateDraft({ effectIds: next });
  }
  async function submit(resume?: EditBatch) {
    if (!pending && !resume && (!recordsLoaded || reads.failed)) return;
    if (!pending && !resume && hasOverlappingEdit) { showExistingEdit(); return; }
    if (submittingRef.current || pendingJob || !source || (!pending && !resume && (!ready || !selectionReady || !selected.length || blocked || !materialsReady || requiredPictureIssue))) return;
    const input: EditBatchInput = pending || (resume ? { request_id: resume.request_id, project_id: resume.project_id, source_job_id: resume.source_job_id, ...(resume.video_aspect ? {video_aspect:resume.video_aspect} : {}), effect_ids: resume.effect_ids, instruction: resume.instruction, materials: resume.materials,
      ...(resume.required_article_images?.length ? { required_article_images: resume.required_article_images } : {}) } : { request_id: crypto.randomUUID(), project_id: projectId, source_job_id: sourceId, effect_ids: selected, ...(!single && (adapter.sourceAspect === "portrait" || adapter.sourceAspect === "landscape") ? {video_aspect:adapter.sourceAspect} : {}), instruction: draft.instruction?.trim() || "", materials: draft.materials || [],
      ...(requiredImages.length ? { required_article_images: requiredImages } : {}) });
    if (input.project_id !== projectId || input.source_job_id !== sourceId) return;
    submittingRef.current = true; setSubmitting(true); setNotice(""); setOperationError("");
    if (!pending && adapter.updateDraft({ pending: input }) === false) {
      submittingRef.current = false; setSubmitting(false);
      setOperationError("本次提交未能保存在本机，请检查草稿保存提示后重试。");
      return;
    }
    try {
      // Re-send the persisted identical request after uncertain network outcomes.
      if (!await confirmTaskFee(feeInput(input.request_id), '开始剪辑')) { if (!pending && !resume) clearPending(input.request_id); return; }
      const batch = await adapter.start(input);
      if (!live.current) return;
      accept(batch); setView("progress"); setShowHistory(false); refresh();
    } catch (error) {
      if (live.current) {
        const rejected = definitiveRejection(error);
        if (error instanceof ApiError && error.code === "edit_already_active") void reloadRecords();
        if (rejected) { clearPending(input.request_id); refresh(); void loadCatalog(); }
        setOperationError(error);
        if (isAuthenticationError(error)) onAuthError(error);
      }
    } finally { submittingRef.current = false; if (live.current) setSubmitting(false); }
  }
  async function act(job: EffectVersion, action: "cancel" | "select" | "resume") {
    if (workingRef.current.has(job.id) || action === "select" && (blocked || job.stale || job.status !== "succeeded")
      || action === "resume" && !canContinue(job)) return;
    workingRef.current.add(job.id);
    setWorking(previous => [...previous, job.id]); setNotice(""); setOperationError("");
    try {
      if (action === "cancel") await adapter.cancel(job.id);
      else if (action === "select") await adapter.select(job.id);
      else {
        if (job.stale && !await confirm({ title: "按原输入继续剪辑？", message: job.can_resume ? "当前稿件或选用视频已变化。将使用这条任务保存的原稿件、原视频和剪辑设置，保留已有素材和工程，从未完成步骤继续。当前内容不会被替换。" : "当前稿件或选用视频已变化。将使用这条任务保存的原稿件、原视频和剪辑设置，保留已完成片段，只处理未完成部分。当前内容不会被替换。", confirmLabel: "按原输入继续", cancelLabel: "暂不继续" })) return;
        if (!live.current || !active) return;
        const continued = await adapter.resume!(job.id, job.stale);
        if (continued.id !== job.id || continued.project_id !== job.project_id || continued.source_job_id !== job.source_job_id
          || effectOf(continued) !== effectOf(job) || (continued.effect_revision || continued.inputs.options?.effect_revision) !== (job.effect_revision || job.inputs.options?.effect_revision))
          throw new ApiError(502, "submission_uncertain", "暂时无法确认继续剪辑的结果，请重新读取任务。");
        if (live.current) setCreatedJobs(previous => [continued, ...previous.filter(item => item.id !== continued.id)]);
      }
      if (live.current) { if (action === "select") setAdopted(job.id); refresh(); }
    } catch (error) { if (live.current) { setOperationError(error); if (isAuthenticationError(error)) onAuthError(error); if (action === "resume") refresh(); } }
    finally { workingRef.current.delete(job.id); if (live.current) setWorking(previous => previous.filter(id => id !== job.id)); }
  }
  async function run(options?: Record<string, unknown>) {
    const saved = latest.current.adapter.draft.pendingJob;
    if (submittingRef.current || pending || !source || (!saved && (!ready || blocked || !options))) return;
    const input: EffectJobInput = saved || { request_id: crypto.randomUUID(), project_id: projectId, source_job_id: sourceId, options: { materials: draft.materials || [], ...options! } };
    if (input.project_id !== projectId || input.source_job_id !== sourceId) return;
    if (!saved && adapter.updateDraft({ pendingJob: input }) === false) { setOperationError("本次提交未能保存在本机，请检查草稿保存提示后重试。"); return; }
    submittingRef.current = true; setSubmitting(true); setNotice(""); setOperationError("");
    try {
      if (!await confirmTaskFee(feeInput(input.request_id), '开始剪辑')) {
        if (!saved) latest.current.adapter.updateDraft({ pendingJob: undefined });
        return;
      }
      const job = await adapter.run(input);
      if (!live.current) return;
      if (job.project_id !== projectId || job.source_job_id !== sourceId || job.request_id !== input.request_id) throw new ApiError(502, "submission_uncertain", "暂时无法确认提交结果，请查看上次提交。");
      setCreatedJobs(previous => [job, ...previous.filter(item => item.id !== job.id)]);
      latest.current.adapter.updateDraft({ pendingJob: undefined });
      setModify(undefined); setView("progress"); refresh();
    } catch (error) {
      if (!live.current) return;
      if (definitiveRejection(error)) latest.current.adapter.updateDraft({ pendingJob: undefined });
      setOperationError(error); if (isAuthenticationError(error)) onAuthError(error);
    } finally { submittingRef.current = false; if (live.current) setSubmitting(false); }
  }
  // Standalone revisions are not necessarily batch children; refresh their server state as well.
  const runningJobs = versions.some(jobRunning);
  useEffect(() => {
    if (!active || !runningJobs) return;
    const timer = setInterval(refresh, 3500);
    return () => clearInterval(timer);
  }, [active, runningJobs]);
  useEffect(() => {
    if (pendingJob && adapter.jobs.some(job => job.request_id === pendingJob.request_id && job.project_id === projectId && job.source_job_id === sourceId)) adapter.updateDraft({ pendingJob: undefined });
  }, [adapter.jobs, pendingJob?.request_id]);
  function retry(job: EffectVersion) {
    if (!source) return;
    if (!effectOf(job) && adapter.retryLegacy) { adapter.retryLegacy(job); return; }
    void run({ ...job.inputs.options, materials: job.inputs.options?.materials, ...(effectOf(job) ? { effect_id: effectOf(job) } : {}) });
  }
  const linkedMaterials = <LinkedMaterials value={draft.materials || []} onChange={materials => adapter.updateDraft({ materials })}
    disabled={!source || blocked || submitting || !!pending || !!pendingJob} onAuthError={onAuthError} onReadinessChange={setMaterialsReady} />;
  return <section ref={region} className="ee-studio" aria-label="选择剪辑效果" onPlayCapture={pauseOtherVideoPreviews}>
    {catalogError && <p className="pd-error-text" role="alert">{catalogError} <button type="button" className="pd-text-button" onClick={() => void loadCatalog()}>重试</button></p>}
    {!loaded && !catalogError && !templates.readError && !templates.updateError && <p className="ee-caption" role="status">正在读取模板目录…</p>}
    <nav className="ee-workspace-tabs" aria-label="剪辑工作区"><button type="button" aria-pressed={view==='templates'} onClick={()=>setView('templates')}>选择模板</button><button type="button" aria-pressed={view==='progress'} onClick={()=>setView('progress')}>本次剪辑{currentVersions.length>0?` · ${currentVersions.length} 个版本`:''}</button></nav>
    {view==='templates' && (versions.length>0 || pending || pendingJob) && <div className="ee-progress-link"><span>{versions.some(jobRunning)?'剪辑仍在进行':'已有剪辑记录'} · 已完成 {currentVersions.filter(job=>job.status==='succeeded').length} / {currentTotal} 个版本</span><button type="button" className="pd-text-button" onClick={()=>setView('progress')}>查看制作进度</button></div>}
    <div className="ee-template-pane" hidden={view!=='templates'}>
    <TemplateBrowser onEditAspect={adapter.onEditAspect} aspectLabel={single ? "源视频比例" : "成片比例"} selectionMode={adapter.selectionMode} requiredAspect={adapter.sourceAspect} hideUnavailablePersonal={single} items={pickerCatalog} selected={selected} hasSource={source} mode={adapter.presenterMode} duration={adapter.sourceDuration}
      sourceLabel={adapter.sourceLabel} storageKey={adapter.preferencesKey || adapter.projectId} browseKey={adapter.key} active={active && view==='templates'} busy={syncingTemplates}
      disabled={submitting || !!pending || !!pendingJob} updateState={templates} onSync={()=>void templates.check()} onChoose={chooseTemplate}
      details={effect=><>
        {!effect.available && effect.personal_package && <PersonalTemplateImport id={effect.id} disabled={syncingTemplates || blocked || submitting || !!pending || !!pendingJob} onReady={loadCatalog} onError={error=>{readFailure(error);setCatalogError(message(error));}}/>}
        {selected.includes(effect.id) && effect.supplemental_inputs && <TemplateInputs id={effect.id} disabled={syncingTemplates || blocked || submitting || !!pending || !!pendingJob} onError={error=>{readFailure(error);setCatalogError(message(error));}}/>}
      </>}/>
    {selectionIssues.map(reason=><p key={reason} className="ee-notice">{reason}</p>)}
    {!syncingTemplates && unavailableSelections.map(effect => <p className="ee-notice" key={effect.id}>
      {effect.name}：{unavailableReason(effect)}
      {templateNeedsPreparation(effect)
        ? <button type="button" className="pd-text-button" disabled={submitting || !!pending || !!pendingJob} onClick={() => { preparationAttempts.current.add(effect.id); void prepareTemplate(effect.id); }}>重新准备模板</button>
        : <button type="button" className="pd-text-button" onClick={() => { setPreparationErrors(previous => ({ ...previous, [effect.id]: "" })); void loadCatalog(); }}>重新检查</button>}
    </p>)}
    {article && <section className="ml-linked" aria-label="文章来源和指定画面">
      <header><h3>文章来源</h3></header>
      <p>{article.title}</p>
      <ArticlePictures key={article.sha256} images={article.images} selected={requiredImages}
        onChange={requiredArticleImages => adapter.updateDraft({ requiredArticleImages })}
        disabled={blocked || submitting || syncingTemplates || !!pending || !!pendingJob}
        compatible={articleReady} reason={pictureMismatch || undefined}
        onSwitch={!pictureMismatch && pictureEffect ? () => adapter.updateDraft({ effectIds: [pictureEffect.id] }) : undefined} />
    </section>}
    {requiredPictureIssue && <p className="ee-notice" role="alert">请恢复支持的模板或重新选择指定画面，之前的选择已保留。
      {!article && <button type="button" className="pd-text-button" disabled={blocked || submitting || !!pending || !!pendingJob}
        onClick={() => adapter.updateDraft({ requiredArticleImages: [] })}>取消全部指定</button>}</p>}
    {single ? <details open={draft.materials?.length ? true : undefined}><summary>补充素材（选填）</summary>{linkedMaterials}</details> : linkedMaterials}
    <div className="ee-submit-row"><details className="ee-extra"><summary>补充要求（选填）</summary><textarea aria-label="共同剪辑要求" rows={3} maxLength={6000} placeholder="例如：背景音乐轻一点，字幕大一些。" value={draft.instruction || ""} disabled={submitting || !!pending || !!pendingJob} onChange={event => adapter.updateDraft({ instruction: event.target.value })} /></details><button type="button" className="pd-primary ee-generate" disabled={submitting || !!pendingJob || (!pending && (!recordsLoaded || reads.failed || !ready || !selectionReady || blocked || !selected.length || !materialsReady || requiredPictureIssue))} onClick={() => void submit()}>{submitting ? "正在提交…" : pending ? "查看上次提交" : hasOverlappingEdit ? "查看进行中的剪辑" : single ? "开始剪辑" : `开始剪辑${selected.length ? ` · ${selected.length} 个版本` : ""}`}</button></div>
    {adapter.unavailableMessage && <p className="pd-muted">{adapter.unavailableMessage}</p>}
    <small className="ee-caption">在本机剪辑，使用已连接的 AI 账号。每个效果分别保存为一个版本。</small>
    </div>
    {pendingJob && <p className="ee-notice">上次剪辑提交尚未确认。<button type="button" className="pd-text-button" disabled={submitting} onClick={() => void run()}>查看上次提交</button></p>}
    {operationError && <p className="pd-error-text" role="alert">{operationError}</p>}
    <ReadFeedback value={reads} onRetry={() => void reloadRecords()} />
    {notice && <p className="ee-notice" role="status">{notice}</p>}
    <div className="ee-progress-pane" hidden={view!=='progress'}>
    <div className="ee-progress-summary"><div><h3>{currentVersions.length>0 && !batchIncomplete && currentVersions.every(job=>job.status==='succeeded')?'剪辑完成，选择满意的版本':'本次剪辑进度'}</h3><p>每个模板分别保存为一个版本。已完成的视频可以先查看和选用。</p></div><strong>{currentVersions.filter(job=>job.status==='succeeded').length} / {currentTotal}<small>个版本已完成</small></strong></div>
    <div className="ee-template-summary"><span>本次模板：{(latestBatch?.effect_ids || selected).map(effectName).join('、') || '尚未选择'}</span><button type="button" className="pd-text-button" onClick={()=>setView('templates')}>返回模板库</button></div>
    {pending && <p className="ee-notice">上次提交尚未确认，沿用原请求核对。<button type="button" className="pd-secondary" disabled={submitting} onClick={()=>void submit()}>查看上次提交</button></p>}
    <div className="ee-history-toggle"><OpenTaskCenter/><button type="button" className="pd-text-button" onClick={()=>setShowHistory(value=>!value)}>{showHistory?'只看本次剪辑':`查看全部历史版本 · ${versions.length}`}</button></div>
    {batches.some(batch => ["partial", "needs_input"].includes(batch.status)) && <p className="ee-notice">部分版本未完成，已完成的视频可以继续查看和选用。</p>}
    {batches.filter(batch => batch.source_job_id === sourceId && (batch.children?.some(child => !child.job_id) || batch.error)).map(batch => <div className="ee-batch-issue" key={batch.id}>{batch.error && <p>{typeof batch.error === "string" ? batch.error : batch.error.message}</p>}{batch.errors?.map(error => <p key={error.effect_id} data-edit-effect-issue={error.effect_id} tabIndex={-1}><strong>{effectName(error.effect_id)}</strong> {error.message} <button type="button" className="pd-text-button" disabled={!ready || !methodReady(error.effect_id) || blocked || submitting || !!pending || !!pendingJob} onClick={() => void run({ effect_id: error.effect_id, instruction: batch.instruction, materials: batch.materials, required_article_images: batch.required_article_images })}>重新剪辑</button></p>)}{batch.status !== "needs_input" && batch.children?.some(child => !child.job_id && !child.error) && <button type="button" className="pd-secondary" disabled={submitting || !!pending || !!pendingJob || blocked || !ready} onClick={() => void submit(batch)}>继续剪辑未完成的版本</button>}</div>)}
    <div className="ee-results-heading"><h4>{showHistory?"历史版本":"本次版本"} <span>{scopedVersions.length}</span></h4><div className="ee-results-tools">{versions.length > 0 && <input type="search" aria-label="搜索任务编号或剪辑名称" placeholder="搜索任务编号或剪辑名称" value={search} onChange={event => setSearch(event.target.value)} />}{showComparison && <button type="button" className="pd-primary ee-compare-entry" disabled={compared.length < 2} onClick={openComparison}>查看对比{compared.length ? ` · ${compared.length} 个版本` : ""}</button>}</div></div>
    {batches.length > 0 && <div className="ee-batch-records">{batches.filter(batch => !query || [batch.id, batch.business_number, ...batch.jobs.flatMap(job => [job.id, job.business_number, effectOf(job), jobName(job)])].some(value => value?.toLowerCase().includes(query))).map(batch => <TaskNumber key={batch.id} label="主任务编号" value={batch.business_number || batch.id} />)}</div>}
    {!versions.length ? <div className="ee-empty">选择模板并开始剪辑后，在这里查看进度、看片和调整。</div> : !visibleVersions.length ? <div className="ee-empty">没有找到对应的视频。</div> : <div className="ee-results">{visibleVersions.map(job => <article className={`ee-result ${adopted === job.id && job.status === "succeeded" ? "is-adopted" : ""}`} key={job.id} data-edit-job-id={job.id} tabIndex={-1}>
      <header><strong>{jobName(job)}<span>{versionLabel(job)}</span></strong><span className="ee-result-status">{adopted === job.id && job.status === "succeeded" ? "已选用" : reads.failed && jobRunning(job) ? "进度暂未更新" : jobStatuses[job.status]}</span></header>
      {job.status === "succeeded" ? <MediaPreview ref={videoRef} controls preload="metadata" src={job.file_url} onPlay={event => onlyPlay(event.currentTarget)} aria-label={`${jobName(job)} ${versionLabel(job)}`} /> : <div className="ee-job-state">{catalog.find(item=>item.id===effectOf(job))?.poster_url && <img className="ee-progress-poster" src={catalog.find(item=>item.id===effectOf(job))!.poster_url} alt="所选模板封面" loading="lazy"/>}<TaskProgressStatus status={job.status} label={jobStatuses[job.status] || '查看进度'} stage={job.stage} progress={job.progress} stale={reads.failed && jobRunning(job)} />{job.error?.message && <p role="alert">{resumeMessage(job.error)}</p>}</div>}
      <LongEditDetails onResume={adapter.resume ? () => void act(job, "resume") : undefined} resumeDisabled={!canContinue(job)} focusSegmentId={navigationTarget?.job_id === job.id ? navigationTarget.segment_id : undefined} job={job} onModifySegment={canOpenRevision(job) ? (start, end) => openRevision(job, { start, end }) : undefined} />
      <ResultReview job={job} />
      {job.stale && !job.editing_retired && <p className="ee-unavailable">{job.can_resume_original ? (job.can_resume ? "当前稿件或选用视频已变化，可按原输入继续，已有素材和工程会保留。" : "当前稿件或选用视频已变化，可按原输入继续，已完成片段会保留。") : "对应的稿件或视频已更改。"}</p>}
      <TaskNumber label="任务编号" value={job.business_number || job.id} />
      <EditTaskSupport scope={adapter.key.startsWith("production:") ? "production" : "ai-edit"} id={job.id} onAuthError={onAuthError} />
      {job.editing_retired && <p className="ee-unavailable">{job.retirement_message || '此旧剪辑方式已停用，历史结果保留。'}</p>}
      <footer>{job.status === "succeeded" && job.file_url && <OpenFilmProject jobId={job.id} production={adapter.feeScope === "production"} refresh={async () => { await onRefresh?.(); }} />}{single && job.status === "succeeded" && job.file_url && <FileDownloadLink fileUrl={job.file_url} className="pd-primary">保存视频</FileDownloadLink>}{job.editing_retired && job.status !== 'succeeded' ? <button type="button" className="pd-secondary" disabled={submitting || !!pending || !!pendingJob || !!working.length} onClick={() => { void (async () => { setOperationError(''); setWorking(previous => [...previous, job.id]); try { if (adapter.reuseSource) await adapter.reuseSource(job); else if (!source || job.source_job_id !== sourceId) throw new Error('请先打开原视频，再选择当前模板。'); adapter.updateDraft({effectIds: []}); setView('templates'); } catch (error) { setOperationError(message(error)); } finally { setWorking(previous => previous.filter(id => id !== job.id)); } })(); }}>使用原素材重新剪辑</button> : job.status === "succeeded" ? <>{showComparison && <label className="ee-compare-choice"><input type="checkbox" aria-label={`加入对比 ${jobName(job)} · ${versionLabel(job)}`} checked={compareIds.includes(job.id)} disabled={!compareIds.includes(job.id) && compareIds.length >= maxEffectSelections} onChange={event => setCompareIds(previous => event.target.checked ? [...previous, job.id] : previous.filter(id => id !== job.id))} />加入对比</label>}{!job.editing_retired && isEffectId(effectOf(job)) && canRevise(job) && <button type="button" className="pd-text-button" disabled={!canOpenRevision(job)} onClick={() => openRevision(job)}>修改</button>}<button type="button" className="pd-secondary" disabled={blocked || job.stale || adopted === job.id || working.includes(job.id)} onClick={() => void act(job, "select")}>{adopted === job.id ? "已选用" : "选用"}</button></> : jobRunning(job) ? <button type="button" className="pd-secondary" disabled={working.includes(job.id)} onClick={() => void act(job, "cancel")}>停止</button> : resumable(job) && adapter.resume ? !(navigationTarget?.job_id === job.id && longEditOf(job)?.segments.some(segment => segment.id === navigationTarget.segment_id && !["succeeded", "ready"].includes(segment.status))) && <ResumeEdit key={job.updated_at} job={job} disabled={!canContinue(job)} busy={working.includes(job.id)} onResume={() => void act(job, "resume")} /> : <button type="button" className="pd-secondary" disabled={!canRetry(job) || blocked || submitting || !!pending || !!pendingJob || !ready || job.stale || job.status === "reconciliation_required"} onClick={() => retry(job)}>重新剪辑</button>}</footer>
    </article>)}</div>}
    {compared.length > 0 && <div className="ee-compare-bar"><span>已加入 {compared.length} 个版本{compared.length < 2 ? "，再选一个即可对比" : ""}</span><button type="button" className="pd-primary" disabled={compared.length < 2} onClick={openComparison}>查看对比 · {compared.length} 个版本</button></div>}
    </div>
    {comparing && <ProductionModal title="对比视频" wide onClose={() => setComparing(false)}><EditVideoComparison items={compared.map(job => ({ id: job.id, title: `${jobName(job)} · ${versionLabel(job)}`, src: job.file_url, footer: <><ResultReview job={job} /><button type="button" className="pd-primary" disabled={blocked || job.stale || adopted === job.id || working.includes(job.id)} onClick={() => void act(job, "select")}>{adopted === job.id ? "已选用" : "选用这个版本"}</button></> }))} /></ProductionModal>}
    {modify && <ProductionModal title={`修改 ${jobName(modify)} · ${versionLabel(modify)}`} onClose={() => setModify(undefined)}><div className="ee-modify">
      <label htmlFor="ee-revision-instruction">修改要求</label><textarea id="ee-revision-instruction" autoFocus rows={5} maxLength={6000} placeholder="例如：保留现有画面和原声，把这段字幕放大。" value={instruction} onChange={event => setInstruction(event.target.value)} />
      {longEditOf(modify) && <details className="ee-range-settings" open={rangeRequested || undefined}><summary>只修改指定时间段（选填）</summary>
        <div className="ee-time-range"><label>开始时间（秒）<input inputMode="decimal" value={rangeStart} placeholder="例如 60" onChange={event => setRangeStart(event.target.value)} /></label><label>结束时间（秒）<input inputMode="decimal" value={rangeEnd} placeholder="例如 90" onChange={event => setRangeEnd(event.target.value)} /></label></div>
        {longEditOf(modify) && <p className="ee-caption">按视频时间选择范围，只重新剪辑对应片段，完成后合成完整视频。</p>}
        {rangeError && <p className="pd-error-text" role="alert">{rangeError}</p>}
      </details>}
      <p className="ee-caption">以这个版本为基础剪辑，另存为新版本，原视频保留。</p>
      <button type="button" className="pd-primary" disabled={!instruction.trim() || !!rangeError || !canRevise(modify) || !ready || blocked || submitting || !!pending || !!pendingJob} onClick={() => {
        if (!source || rangeError) return;
        const { target_time_range: _oldRange, segment_ids: _oldSegments, ...previousOptions } = modify.inputs.options || {};
        void run({ ...previousOptions, materials: previousOptions.materials, effect_id: effectOf(modify) || undefined, effect_revision: modify.effect_revision || modify.inputs.options?.effect_revision, reference_edit_job_id: modify.id, instruction: instruction.trim(), ...(rangeRequested ? { target_time_range: range } : {}) });
      }}>按要求剪辑</button>
    </div></ProductionModal>}
  </section>;
}
