import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FileDownloadLink } from "./LocalFileActions";
import MediaPreview from "./MediaPreview";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, MediaAsset, MediaJob } from "./api";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import MediaLibrary from "./MediaLibrary";
import TaskNumber from "./TaskNumber";
import { formatTaskDuration, formatTaskTime } from "./task-history-api";
import ReferenceGeneration from "./ReferenceGeneration";
import ReferenceReplacement from "./ReferenceReplacement";
import type { ReferenceJob, ReferenceExecution } from "./reference-generation-api";
import "./reference-video.css";
import "./reference-layout-system.css";
import "./local-draft.css";

type RemixConfig = { node_executable: string; hypit_entry: string; chrome_path: string };
type RemixEnvironment = {
  status: "missing" | "unchecked" | "checking" | "preparing" | "ready" | "failed" | "interrupted" | "retired";
  stage: string;
  message: string;
  error: { code: string; message: string } | null;
  version: string | null;
  required_version: string;
  can_prepare: boolean;
};
function environmentRunning(value: RemixEnvironment | null) {
  return value?.status === "checking" || value?.status === "preparing";
}
type ReferenceDraft = { referenceId: string; presenterId: string; brief: string; transcript: string };
type ReferenceVideoProps = {
  onPrepareVideo?: (id: string) => void;
  onEditVideo?: (id: string) => void;
  active: boolean;
  userId: string;
  onAuthError: (error: unknown) => void;
  onCreateVideo: (value: {script: string; title: string}) => void;
};
const emptyReferenceDraft = (): ReferenceDraft => ({ referenceId: "", presenterId: "", brief: "", transcript: "" });
function isReferenceDraft(value: unknown): value is ReferenceDraft {
  if (typeof value !== "object" || value === null) return false;
  const draft = value as Partial<ReferenceDraft>;
  return typeof draft.referenceId === "string" && typeof draft.presenterId === "string"
    && typeof draft.brief === "string" && typeof draft.transcript === "string";
}
type PlanVersion = { version: number; analysis: string; own_script: string; updated_at: string };
const statusNames: Record<ReferenceJob["status"], string> = {
  awaiting_analysis: "等待 WorkBuddy 分析",
  ready: "改编方案待制作",
  running: "正在渲染",
  succeeded: "制作完成",
  failed: "制作失败",
  interrupted: "制作已中断",
};
function progressNeedsQuery(value: ReferenceExecution) {
  return (value.status === "failed" || value.status === "interrupted") && Boolean(value.build_submission_pending
    || (value.build_id && value.hypit_outcome !== "failed" && value.hypit_outcome !== "complete"));
}
function jobStatusLabel(value: ReferenceExecution & { workflow_mode?: string; legacy_read_only?: boolean }) {
  if (value.legacy_read_only) return value.status === "succeeded" ? "历史成片" : progressNeedsQuery(value) ? "原构建待核对" : "历史任务";
  if (value.workflow_mode === "replacement" && value.status === "ready") return "人物或商品替换";
  return progressNeedsQuery(value) ? "制作进度待查询" : statusNames[value.status as ReferenceJob["status"]] || "";
}
function stageLabel(stage: string) {
  const labels: Record<string, string> = {
    ...statusNames,
    "工作台已重启，可继续查询原 Hypit 构建": "工作台已重启，可继续查看上次制作进度",
    "恢复原 Hypit 构建": "正在恢复上次视频制作",
    "检查改编视频": "正在检查改编方案",
    "Hypit 正在渲染": "正在合成视频画面",
    "准备 Hypit 渲染": "正在准备视频制作",
  };
  return labels[stage] || stage;
}
function ReferencePlayer({ src, label }: { src: string; label: string }) {
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => { setFailed(false); setAttempt(0); }, [src]);
  return <div className="reference-video-preview">
    <MediaPreview key={`${src}:${attempt}`} className="reference-player" hidden={failed} aria-label={label} controls preload="metadata" src={src} onError={() => setFailed(true)}/>
    {failed && <div className="reference-preview-error" role="alert"><p>{label}暂时无法播放，请检查视频文件是否可用后重试。</p><button type="button" className="secondary" onClick={() => { setFailed(false); setAttempt(value => value + 1); }}>重试播放</button></div>}
  </div>;
}
function instruction(job: ReferenceJob) {
  return `请使用 superip-reference-video Skill，通过工作台连接器分析参考视频任务 ${job.id}，结合我的改编要求制作自己的脚本与画面方案，保存后等待我在工作台确认制作。${job.plan_compatibility?.status === "needs_update" ? "请保留现有口播稿，将画面方案另存为兼容当前视频合成组件的新版本，保留原历史版本。" : ""}`;
}
function timestamp(value: number) {
  if (!Number.isFinite(value)) return "—";
  return `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, "0")}`;
}
function ReferenceExecutionRecord({ value, current = false }: { value: ReferenceExecution; current?: boolean }) {
  const hasStarted = Boolean(value.started_at && Number.isFinite(Date.parse(value.started_at)));
  const hasFinished = Boolean(value.finished_at && Number.isFinite(Date.parse(value.finished_at)));
  const hasDuration = typeof value.elapsed_seconds === "number" && Number.isFinite(value.elapsed_seconds) && value.elapsed_seconds >= 0;
  const recordedStatus = current ? jobStatusLabel(value) : value.status && (statusNames[value.status as ReferenceJob["status"]] || (value.status === "complete" ? "制作完成" : ""));
  return <article className="reference-execution" data-execution-id={value.execution_id || (!current ? value.id : undefined) || undefined}>
    <h3>{current ? "当前制作" : "此前制作"}{recordedStatus && <span>{recordedStatus}</span>}</h3>
    <TaskNumber label={current ? "本次制作编号" : "制作编号"} value={value.execution_id || (!current ? value.id : null)} />
    <TaskNumber label="合成编号" value={value.build_id} />
    {(hasStarted || hasFinished || hasDuration) && <dl className="reference-execution-times">
      {hasStarted && <div><dt>开始时间</dt><dd>{formatTaskTime(value.started_at!)}</dd></div>}
      {hasFinished && <div><dt>结束时间</dt><dd>{formatTaskTime(value.finished_at!)}</dd></div>}
      {hasDuration && <div><dt>制作耗时</dt><dd>{formatTaskDuration(value.elapsed_seconds!)}</dd></div>}
    </dl>}
  </article>;
}
export default function ReferenceVideo(props: ReferenceVideoProps) {
  return <ReferenceVideoForUser key={props.userId} {...props} />;
}

function ReferenceVideoForUser({ active, userId, onAuthError, onCreateVideo, onPrepareVideo, onEditVideo }: ReferenceVideoProps) {
  const confirm = useConfirmDialog(active);
  const draft = useLocalDraft({ userId, kind: "reference-video", initialValue: emptyReferenceDraft, validate: isReferenceDraft });
  const latestDraft = useRef(draft.value);
  latestDraft.current = draft.value;
  const [assets, setAssets] = useState<MediaAsset[]>([]);
  const [presenters, setPresenters] = useState<MediaJob[]>([]);
  const [jobs, setJobs] = useState<ReferenceJob[]>([]);
  const [jobSearch, setJobSearch] = useState("");
  const [jobsLoaded, setJobsLoaded] = useState(false);
  const [detailError, setDetailError] = useScopedError();
  const [job, setJob] = useState<ReferenceJob | null>(null);
  const latestJob = useRef(job);
  latestJob.current = job;
  const presenterConfirmation = useRef<AbortController | null>(null);
  const [selected, setSelected] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [createMode, setCreateMode] = useState<"adaptation" | "replacement">("replacement");
  const replacementMode = showCreate || !job ? createMode === "replacement" : job.workflow_mode === "replacement";
  const legacyReadOnly = Boolean(job && !showCreate && job.workflow_mode !== "replacement" && job.workflow_mode !== "scenario");
  const [referenceLibraryOpen, setReferenceLibraryOpen] = useState(false);
  useEffect(() => { if (!active) setReferenceLibraryOpen(false); }, [active]);
  const { referenceId, presenterId, brief, transcript } = draft.value;
  const updateDraftField = useCallback(<K extends keyof ReferenceDraft,>(field: K, value: ReferenceDraft[K]) => {
    draft.update(previous => ({ ...previous, [field]: value }));
  }, [draft.update]);
  const setReferenceId = useCallback((value: string) => updateDraftField("referenceId", value), [updateDraftField]);
  const setPresenterId = useCallback((value: string) => updateDraftField("presenterId", value), [updateDraftField]);
  const setBrief = useCallback((value: string) => updateDraftField("brief", value), [updateDraftField]);
  const setTranscript = useCallback((value: string) => updateDraftField("transcript", value), [updateDraftField]);
  async function continueFinishedVideo(mode: "cover" | "edit") {
    const source = latestJob.current;
    if (!source || source.status !== "succeeded" || busy) return;
    setBusy(true); setContinuing(mode); setError("");
    try {
      const result = await api<{ job: MediaJob }>(`/remix/jobs/${encodeURIComponent(source.id)}/materials`, { method: "POST", body: JSON.stringify({ expected_version: source.version }), signal: AbortSignal.timeout(600000) });
      if (!alive.current || latestJob.current?.id !== source.id || latestJob.current.version !== source.version) return;
      if (mode === "cover") onPrepareVideo?.(result.job.id); else onEditVideo?.(result.job.id);
    } catch (error) { if (alive.current) { setError(error instanceof Error ? error : "视频保存未完成，原成片仍保留。"); if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error); } }
    finally { if (alive.current) { setBusy(false); setContinuing(null); } }
  }
  const [bindingId, setBindingId] = useState("");
  const [continuing, setContinuing] = useState<"cover" | "edit" | null>(null);
  const [config, setConfig] = useState<RemixConfig | null>(null);
  const [settings, setSettings] = useState<RemixConfig | null>(null);
  const [environment, setEnvironment] = useState<RemixEnvironment | null>(null);
  const latestEnvironment = useRef(environment);
  latestEnvironment.current = environment;
  const [environmentError, setEnvironmentError] = useScopedError();
  const [environmentSubmitting, setEnvironmentSubmitting] = useState(false);
  const environmentRequest = useRef<Promise<RemixEnvironment | null> | null>(null);
  const environmentGeneration = useRef(0);
  const settingsRef = useRef<HTMLDetailsElement>(null);
  const activeRef = useRef(active);
  activeRef.current = active;
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [planHistory, setPlanHistory] = useState<PlanVersion[] | null>(null);
  const [planHistoryError, setPlanHistoryError] = useScopedError();
  const [planHistoryLoading, setPlanHistoryLoading] = useState(false);
  const planHistoryRequest = useRef<string | null>(null);
  const planHistoryVersion = useRef<number | null>(null);
  const alive = useRef(false);
  const generation = useRef(0);
  const detailGeneration = useRef(0);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const handoffRef = useRef<HTMLDetailsElement>(null);
  const createRequest = useRef<{payload: string; id: string} | null>(null);
  const fail = useCallback((failure: unknown) => {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    else setError(failure instanceof Error ? failure : "操作未完成，请重试。");
  }, [onAuthError]);
  const readEnvironment = useCallback(async () => {
    const id = ++environmentGeneration.current;
    try {
      const result = await api<{ environment: RemixEnvironment }>("/remix/environment");
      if (!alive.current) return null;
      if (environmentGeneration.current === id) {
        latestEnvironment.current = result.environment;
        setEnvironment(result.environment);
        setEnvironmentError("");
      }
      return result.environment;
    } catch (failure) {
      if (!alive.current || environmentGeneration.current !== id) return null;
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
      else setEnvironmentError("暂时无法读取视频合成环境，请重试检查。");
      return null;
    }
  }, [onAuthError]);
  const runEnvironmentAction = useCallback((action: "check" | "prepare") => {
    if (environmentRequest.current) return environmentRequest.current;
    if (environmentRunning(latestEnvironment.current)) return Promise.resolve(latestEnvironment.current);
    setEnvironmentSubmitting(true);
    setEnvironmentError("");
    ++environmentGeneration.current;
    const request = (async () => {
      try {
        const result = await api<{ environment: RemixEnvironment }>(`/remix/environment/${action}`, { method: "POST" });
        if (!alive.current) return null;
        latestEnvironment.current = result.environment;
        setEnvironment(result.environment);
        setEnvironmentError("");
        return result.environment;
      } catch (failure) {
        if (!alive.current) return null;
        if (failure instanceof ApiError && isAuthenticationError(failure)) {
          onAuthError(failure);
          return null;
        }
        if (failure instanceof ApiError && failure.status >= 400 && failure.status < 500) {
          setEnvironmentError(failure);
          return null;
        }
        // The operation may have started even if its response was lost.
        const recovered = await readEnvironment();
        if (!alive.current) return null;
        if (environmentRunning(recovered)) return recovered;
        setEnvironmentError(failure instanceof Error ? failure : "环境检查未完成，请重试。");
        return null;
      } finally {
        environmentRequest.current = null;
        if (alive.current) setEnvironmentSubmitting(false);
      }
    })();
    environmentRequest.current = request;
    return request;
  }, [onAuthError, readEnvironment]);
  const load = useCallback(async (silent = false) => {
    const id = ++generation.current;
    if (!silent) setLoading(true);
    const results = await Promise.allSettled([
      api<{ items: MediaAsset[] }>("/media/assets"),
      api<{ items: MediaJob[] }>("/media/jobs"),
      api<{ items: ReferenceJob[] }>("/remix/jobs"),
      api<{ config: RemixConfig }>("/remix/config"),
    ]);
    if (!alive.current || generation.current !== id) return;
    const [a, p, j, c] = results;
    if (a.status === "fulfilled") setAssets(a.value.items.filter(asset => asset.kind === "reference_video" || asset.kind === "avatar")); else fail(a.reason);
    if (p.status === "fulfilled") setPresenters(p.value.items.filter(value => value.status === "succeeded")); else fail(p.reason);
    if (j.status === "fulfilled") {
      setJobsLoaded(true);
      setJobs(previous => {
        const incoming = new Map(j.value.items.map(item => [item.id, item]));
        for (const item of previous) {
          const next = incoming.get(item.id);
          if (!next || item.version > next.version) incoming.set(item.id, item);
        }
        return [...incoming.values()];
      });
      setSelected(value => value || j.value.items[0]?.id || "");
    } else fail(j.reason);
    if (c.status === "fulfilled") setConfig(c.value.config); else fail(c.reason);
    setLoading(false);
  }, [fail]);
  useEffect(() => {
    alive.current = true;
    return () => { alive.current = false; generation.current++; detailGeneration.current++; environmentGeneration.current++; };
  }, []);
  useEffect(() => {
    if (!active || replacementMode || legacyReadOnly) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      await readEnvironment();
      if (!cancelled) timer = setTimeout(() => void poll(), environmentRunning(latestEnvironment.current) ? 1500 : 3000);
    }
    void runEnvironmentAction("check").then(() => { if (!cancelled) void poll(); });
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, replacementMode, legacyReadOnly, readEnvironment, runEnvironmentAction]);
  useEffect(() => () => { presenterConfirmation.current?.abort(); }, [active, selected, job?.version]);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh(silent: boolean) {
      await load(silent);
      if (!cancelled) timer = setTimeout(() => void refresh(true), 3000);
    }
    void refresh(false);
    return () => { cancelled = true; generation.current++; clearTimeout(timer); };
  }, [active, load]);
  useEffect(() => {
    if (!active || !selected) { if (!selected) setJob(null); return; }
    const id = ++detailGeneration.current;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await api<{ job: ReferenceJob }>(`/remix/jobs/${encodeURIComponent(selected)}`);
        if (cancelled || detailGeneration.current !== id) return;
        setDetailError("");
        setJob(previous => previous?.id === result.job.id && previous.version > result.job.version ? previous : result.job);
        setJobs(previous => previous.map(value => value.id === result.job.id && value.version <= result.job.version ? result.job : value));
      } catch (failure) { if (!cancelled) { setDetailError(failure instanceof Error ? failure : "任务暂时无法读取。"); fail(failure); } }
      finally { if (!cancelled) timer = setTimeout(() => void poll(), 3000); }
    }
    setJob(null); setDetailError("");
    void poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, selected, fail]);
  useEffect(() => {
    setPlanHistory(null); setPlanHistoryError(""); setPlanHistoryLoading(false);
    planHistoryRequest.current = null; planHistoryVersion.current = null;
  }, [selected]);
  async function loadPlanHistory() {
    if (!job || planHistoryRequest.current === job.id) return;
    const target = job;
    planHistoryRequest.current = target.id;
    setPlanHistoryLoading(true); setPlanHistoryError("");
    try {
      const result = await api<{ versions: PlanVersion[] }>(`/remix/jobs/${encodeURIComponent(target.id)}/plans`);
      if (!alive.current || latestJob.current?.id !== target.id) return;
      setPlanHistory(result.versions); planHistoryVersion.current = target.version;
    } catch (failure) {
      if (!alive.current || latestJob.current?.id !== target.id) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
      else setPlanHistoryError("历史方案暂时无法读取，请重试。");
    } finally {
      if (planHistoryRequest.current === target.id) planHistoryRequest.current = null;
      if (alive.current && latestJob.current?.id === target.id) setPlanHistoryLoading(false);
    }
  }
  async function create() {
    if (busy) return;
    const submittedDraft = draft.value;
    const payload = JSON.stringify({ reference_asset_id: referenceId, brief: replacementMode ? "保留原视频节奏，替换人物或商品" : brief.trim(), transcript: replacementMode ? "" : transcript.trim(), mode: replacementMode ? "replacement" : "adaptation", ...(!replacementMode && presenterId ? { presenter_job_id: presenterId } : {}) });
    if (createRequest.current?.payload !== payload) createRequest.current = {payload, id: crypto.randomUUID()};
    const requestId = createRequest.current.id;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await api<{ job: ReferenceJob }>("/remix/jobs", {
        method: "POST",
        body: JSON.stringify({...JSON.parse(payload), request_id: requestId}),
      });
      if (!alive.current) return;
      setJobs(previous => [result.job, ...previous.filter(value => value.id !== result.job.id)]);
      setSelected(result.job.id); setJob(result.job); createRequest.current = null;
      const cleared = draft.discard(replacementMode ? "视频任务已创建，本地草稿已清除。" : "分析任务已创建，本地草稿已清除。", submittedDraft);
      setShowCreate(false);
      setNotice(cleared
        ? replacementMode ? "" : "参考视频已导入，可以开始分析并生成改编方案。"
        : "参考视频已导入；本地草稿在提交期间有新修改，已保留。新建改编时可继续编辑。",
      );
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function bindPresenter() {
    if (!job || busy || !bindingId || progressNeedsQuery(job)) return;
    const presenter = presenters.find(value => value.id === bindingId);
    if (!presenter || presenter.script !== job.own_script) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await api<{job: ReferenceJob}>(`/remix/jobs/${encodeURIComponent(job.id)}/presenter`, {
        method: "POST", body: JSON.stringify({expected_version: job.version, presenter_job_id: bindingId}),
      });
      if (!alive.current) return;
      setJob(result.job); setJobs(previous => previous.map(value => value.id === result.job.id ? result.job : value));
      setBindingId(""); setNotice("已关联自己的数字人成片。请让 WorkBuddy 读取更新后的任务，按自己的画面和声音检查改编方案。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function clearPresenter() {
    if (!job?.presenter_job_id || busy || job.status === "running" || progressNeedsQuery(job)) return;
    const target = job;
    presenterConfirmation.current?.abort();
    const controller = new AbortController();
    presenterConfirmation.current = controller;
    const accepted = await confirm({
      title: "取消数字人成片关联？",
      message: "取消后可修改口播稿并重新制作数字人，现有数字人成片会保留。",
      details: ["依赖这段数字人成片的方案将暂时无法直接渲染。", "改用原参考视频时会保留原声音；制作前需重新关联成片或调整方案。"],
      confirmLabel: "取消关联", cancelLabel: "保留关联", tone: "danger", signal: controller.signal,
    });
    if (!accepted || controller.signal.aborted || !alive.current || latestJob.current?.id !== target.id || latestJob.current.version !== target.version) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const result = await api<{job: ReferenceJob}>(`/remix/jobs/${encodeURIComponent(target.id)}/presenter/clear`, {
        method: "POST", body: JSON.stringify({expected_version: target.version}),
      });
      if (!alive.current) return;
      setJob(result.job); setJobs(previous => previous.map(value => value.id === result.job.id ? result.job : value));
      setBindingId(""); setNotice("已取消关联。可以让 WorkBuddy 修改口播稿，再生成并关联新的数字人成片。渲染前请重新检查声音来源。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function render() {
    if (!job || busy) return;
    const target = job;
    const resumeBuild = Boolean(target.build_id || target.build_submission_pending) && target.hypit_outcome !== "failed";
    setBusy(true); setError(""); setNotice("");
    try {
      if (!resumeBuild) {
        let current = await runEnvironmentAction("check");
        const deadline = Date.now() + 90000;
        while (environmentRunning(current) && alive.current && activeRef.current && Date.now() < deadline) {
          await new Promise(resolve => setTimeout(resolve, 700));
          if (!alive.current || !activeRef.current) return;
          current = await readEnvironment();
        }
        if (!alive.current || !activeRef.current) return;
        if (current?.status !== "ready") {
          if (environmentRunning(current)) setEnvironmentError("环境检查仍在进行，完成后请再次制作视频。");
          return;
        }
        if (latestJob.current?.id !== target.id || latestJob.current.version !== target.version) {
          setNotice("改编方案已更新，请查看最新内容后再制作视频。");
          return;
        }
      }
      const result = await api<{ job: ReferenceJob }>(`/remix/jobs/${encodeURIComponent(target.id)}/render`, {
        method: "POST", body: JSON.stringify({ expected_version: target.version }),
      });
      if (!alive.current) return;
      setJob(result.job);
      setJobs(previous => previous.map(value => value.id === result.job.id ? result.job : value));
      setNotice(resumeBuild ? "正在查询上次制作进度。" : "已开始制作改编视频，完成后可在这里预览。");
    } catch (failure) {
      if (failure instanceof ApiError && failure.code.startsWith("hypit_") && !failure.code.startsWith("hypit_plan_")) {
        setEnvironmentError(failure);
        await readEnvironment();
        if (alive.current) setEnvironmentError(failure);
      } else fail(failure);
    }
    finally { if (alive.current) setBusy(false); }
  }
  async function saveSettings() {
    if (!settings || busy || environmentSubmitting || environmentRunning(latestEnvironment.current)) return;
    setBusy(true); setError("");
    try {
      const result = await api<{ config: RemixConfig }>("/remix/config", { method: "PUT", body: JSON.stringify(settings) });
      if (!alive.current) return;
      setConfig(result.config); setSettings(null); setNotice("视频合成设置已保存。");
      latestEnvironment.current = null; setEnvironment(null);
      void runEnvironmentAction("check");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(false); }
  }
  async function copy() {
    if (!job || progressNeedsQuery(job)) return;
    try { await navigator.clipboard.writeText(instruction(job)); if (alive.current) setNotice("指令已复制，请发送到 WorkBuddy。"); }
    catch { const details = promptRef.current?.closest("details"); if (details) details.open = true; promptRef.current?.focus(); promptRef.current?.select(); setNotice("请在指令框按 Ctrl+C 复制。"); }
  }
  const boundPresenter = presenters.find(value => value.id === job?.presenter_job_id);
  const presenterScript = job?.presenter_script ?? boundPresenter?.script;
  const presenterMismatch = Boolean(job?.presenter_stale || (job?.presenter_job_id && presenterScript !== undefined && presenterScript !== null && presenterScript !== job.own_script));
  const bindingMatches = Boolean(job?.own_script && presenters.some(value => value.id === bindingId && value.script === job.own_script));
  const resumeBuild = Boolean(job?.build_id || job?.build_submission_pending) && job?.hypit_outcome !== "failed";
  const canRender = job && ["ready", "failed", "interrupted"].includes(job.status) && (!legacyReadOnly || resumeBuild);
  const planNeedsUpdate = job?.plan_compatibility?.status === "needs_update" && !resumeBuild;
  const awaitingProgress = Boolean(job && progressNeedsQuery(job));
  const environmentBusy = environmentSubmitting || environmentRunning(environment);
  function openSettings() {
    if (!settingsRef.current) return;
    settingsRef.current.open = true;
    settingsRef.current.scrollIntoView({ behavior: "smooth", block: "center" });
    if (config) setSettings({ ...config, chrome_path: config.chrome_path || "" });
  }
  const hasPlan = Boolean(job && (job.analysis || job.own_script || job.segments?.length));
  async function discardDraft() {
    const snapshot = draft.value;
    if ((referenceId || presenterId || brief || transcript) && !await confirm({
      title: "丢弃参考视频草稿？", message: "当前草稿的改编要求、补充文字和素材选择会从本机清除，已创建的任务与素材会保留。",
      confirmLabel: "放弃修改", cancelLabel: "继续编辑", tone: "danger",
    })) return;
    if (latestDraft.current !== snapshot) return;
    draft.discard(undefined, snapshot);
    setNotice("");
  }
  async function reloadDraft() {
    const snapshot = draft.value;
    if (!await confirm({
      title: "替换当前窗口草稿？", message: "将读取另一窗口保存的参考视频草稿，当前窗口尚未保存的输入会丢失。",
      confirmLabel: "放弃修改并读取", cancelLabel: "继续编辑", tone: "danger",
    }) || latestDraft.current !== snapshot) return;
    draft.reload();
    setNotice("");
  }
  const draftFailed = draft.status.state === "error" || draft.status.state === "conflict";
  const normalizedSearch = jobSearch.trim().toLocaleLowerCase();
  const filteredJobs = normalizedSearch ? jobs.filter(value => [value.reference?.name, value.brief, value.business_number, value.id, value.execution_id, value.build_id,
    ...(value.execution_history || []).flatMap(record => [record.id, record.execution_id, record.build_id]),
  ].some(field => field?.toLocaleLowerCase().includes(normalizedSearch))) : jobs;
  return <div className="reference-video reference-workspace">
    <div className="page-heading"><div><h1>参考视频</h1><p className="muted">替换参考视频中的人物或商品，查看已有改编方案与成片。</p></div><button className="secondary" disabled={busy || loading} onClick={() => void load()}>{loading ? "正在读取…" : "刷新任务"}</button></div>
    {referenceLibraryOpen && <MediaLibrary kind="reference_video" assets={assets} config={null} selectedId={referenceId} active={active} loading={loading} loadError={error} onSelect={asset => { if (asset.kind !== "reference_video") return; setReferenceId(asset.id); setReferenceLibraryOpen(false); }} onChanged={() => load(true)} onClose={() => setReferenceLibraryOpen(false)} onAuthError={onAuthError} />}
    {error && <div className="alert error" role="alert">{error}</div>}
    {notice && <div className="alert notice" role="status">{notice}</div>}
    {!replacementMode && !legacyReadOnly && (environment?.status !== "ready" || environmentError) && <section className={`panel reference-environment${environmentError || environment?.status === "failed" ? " is-error" : ""}`} aria-label="视频合成环境">
      <div className="reference-environment-message" role={environmentError || environment?.status === "failed" ? "alert" : "status"} aria-live="polite">
        <strong>{environment?.status === "preparing" ? "正在准备视频合成环境" : environmentBusy || !environment ? "正在检查视频合成环境" : "视频合成环境需要处理"}</strong>
        <p>{environmentError || environment?.error?.message || environment?.message || "正在检查本机的视频合成组件。"}</p>
        {!environmentBusy && <p className="footnote">准备时需要联网下载，视频在本机合成。分析与写稿可以继续。</p>}
      </div>
      <div className="reference-environment-actions">
        {environment?.can_prepare && <button type="button" className="primary" disabled={environmentBusy || busy || !!settings} onClick={() => void runEnvironmentAction("prepare")}>{environment?.status === "preparing" ? "正在准备…" : environment?.status === "failed" || environment?.status === "interrupted" ? "重新准备环境" : "准备环境"}</button>}
        <button type="button" className="secondary" disabled={environmentBusy || busy || !!settings} onClick={() => void runEnvironmentAction("check")}>{environment?.status === "checking" || environmentSubmitting ? "正在检查…" : "重试检查"}</button>
        <button type="button" className="text-button" onClick={openSettings}>高级设置</button>
      </div>
      {environmentBusy && <progress aria-label={environment?.status === "preparing" ? "视频合成环境准备进度" : "视频合成环境检查进度"}/>}
    </section>}
    <div className={`reference-layout${jobs.length ? "" : " is-empty"}`}>
      <aside className="panel reference-list">
        <div className="reference-list-heading"><h2>参考任务</h2><span className="count">{normalizedSearch ? `${filteredJobs.length} / ${jobs.length}` : jobs.length}</span></div>
        <input className="reference-job-search" type="search" aria-label="搜索改编任务" placeholder="名称、要求或编号" value={jobSearch} onChange={event => setJobSearch(event.target.value)}/>
        <button className={`secondary reference-new-task ${showCreate || !selected ? "is-selected" : ""}`} disabled={busy} onClick={() => setShowCreate(true)}>＋ 新建替换</button>
        <div className="reference-task-scroll">{jobs.length ? filteredJobs.length ? filteredJobs.map(value => <button className={`reference-task-button ${!showCreate && selected === value.id ? "reference-selected" : ""}`} key={value.id} disabled={busy} aria-current={!showCreate && selected === value.id ? "true" : undefined} onClick={() => { setSelected(value.id); setShowCreate(false); }}><strong>{value.reference?.name || "参考视频"}</strong><span>{jobStatusLabel(value)}</span><small>{value.brief}</small><code className="reference-task-number">{value.business_number || value.id}</code></button>) : <div className="reference-list-empty" role="status"><p className="muted">没有匹配的改编任务。</p><button type="button" className="text-button" onClick={() => setJobSearch("")}>清空搜索</button></div> : <div className="reference-list-empty" role="status"><strong>{!jobsLoaded ? error ? "任务列表暂时无法读取" : "正在读取改编任务…" : "从一条参考视频开始"}</strong><p className="muted">{!jobsLoaded && error ? "点击右上方刷新任务重试。" : "创建后，在这里继续查看分析、改编方案与成片。"}</p></div>}</div>
      </aside>
      <div className="reference-main">
    <section className={`panel reference-create${replacementMode ? " is-replacement" : ""}`} hidden={!showCreate && !!selected}>
      <div className="replacement-modes reference-create-modes" role="group" aria-label="制作方式"><button type="button" aria-pressed={createMode === "replacement"} onClick={() => setCreateMode("replacement")}>替换人物或商品</button><span className="muted">旧参考结构改编已退役，历史方案和成片仍可查看。</span></div>
      <div className="reference-create-heading"><div><h2>{replacementMode ? "选择参考视频" : "导入参考与改编要求"}</h2>{!replacementMode && <p className="muted">选择参考视频，写下你想制作的内容。</p>}</div><button className="primary" form="reference-create-form" type="submit" disabled={busy || loading || !referenceId || (!replacementMode && !brief.trim())}>{busy ? "正在处理…" : replacementMode ? "下一步" : "创建改编任务"}</button></div>
      <div className={`local-draft-state is-${draftFailed ? "error" : draft.status.state}`} role={draftFailed ? "alert" : "status"}><span>{draft.status.message}</span><span>{draft.status.state === "conflict" && <button type="button" className="text-button" onClick={reloadDraft}>重新读取另一窗口草稿</button>}<button type="button" className="text-button" onClick={discardDraft}>丢弃草稿</button></span></div>
      <form id="reference-create-form" onSubmit={event => { event.preventDefault(); void create(); }}><fieldset className="ip-fieldset" disabled={busy}>
        <div className="reference-form-grid"><div><label htmlFor="reference-asset">参考视频</label><select id="reference-asset" required value={referenceId} onChange={event => setReferenceId(event.target.value)}><option value="">选择已添加的视频</option>{assets.map(asset => <option key={asset.id} value={asset.id}>{asset.name}</option>)}</select><button type="button" className="text-button" onClick={() => setReferenceLibraryOpen(true)}>选择或添加参考视频</button></div>
        <div hidden={replacementMode}><label htmlFor="reference-presenter">使用自己的数字人视频（可选）</label><select id="reference-presenter" value={presenterId} onChange={event => setPresenterId(event.target.value)}><option value="">暂不指定</option>{presenters.map(value => <option key={value.id} value={value.id}>{value.avatar?.name || "数字人口播"} · {value.script.slice(0,32)}</option>)}</select><p className="footnote">仅列出已制作成功的口播视频。</p></div></div>
        <div hidden={replacementMode}><label htmlFor="reference-brief">你希望改成什么内容？</label><textarea id="reference-brief" required={!replacementMode} rows={3} value={brief} onChange={event => setBrief(event.target.value)} placeholder="例如：借鉴这条视频的问题—案例—建议结构，改成面向本地创业老板的财税讲解。"/>
        <details><summary>补充参考视频文字（可选）</summary><label htmlFor="reference-transcript">字幕、口播原文或你观察到的内容</label><textarea id="reference-transcript" rows={4} value={transcript} onChange={event => setTranscript(event.target.value)} placeholder="可粘贴已有字幕。不提供时，分析需明确仅依据可获取的画面和材料。"/></details>
        <p className="footnote reference-create-note">参考用于学习节奏、结构和画面表达。创建后可以分析参考、生成新镜头，并选择自己的数字人制作视频。</p></div>
      </fieldset></form>
    </section>
      {!showCreate && selected && <div className="reference-detail">{!job ? <section className="panel"><p className="muted" role={detailError ? "alert" : "status"}>{detailError ? "任务详情暂时无法读取，正在自动重试。" : "正在读取任务…"}</p></section> : <>
        <section className="panel"><div className="list-heading"><h2>{job.reference?.name || "参考视频"}</h2><span className="status-tag">{jobStatusLabel(job)}</span></div><p>{job.brief}</p>{job.stage && (!replacementMode || job.status !== "ready") && <p className="muted">{stageLabel(job.stage)}</p>}{job.status === "running" && <progress max={100} value={job.progress} aria-label="参考改编渲染进度"/>}{job.error && <p className="alert error">{job.error.message}</p>}{!replacementMode && !legacyReadOnly && planNeedsUpdate && <div className="alert notice" role="status"><p>{job.plan_compatibility?.message || "这份画面方案使用旧版视频合成格式，请让 WorkBuddy 保存兼容的新版本。现有口播稿与历史版本会保留。"}</p><button type="button" className="secondary" onClick={() => { if (handoffRef.current) handoffRef.current.open = true; void copy(); }}>复制更新方案指令</button></div>}{canRender && hasPlan && !planNeedsUpdate && <div className="reference-task-actions"><button className="secondary" disabled={busy || jobs.some(value => value.status === "running") || (!resumeBuild && (presenterMismatch || environmentBusy || environment?.status !== "ready" || !!environmentError || !!settings))} onClick={() => void render()}>{busy ? "正在处理…" : resumeBuild ? "继续查看制作进度" : job.status === "ready" ? "按已有画面方案制作" : "重试已有画面方案"}</button><span className="footnote">{presenterMismatch && !resumeBuild ? "口播稿已改变，请先关联一致的数字人成片。" : resumeBuild ? "继续查询已提交的制作任务。" : "请先阅读下方方案，并确认画面与声音来源。"}</span></div>}
          <details><summary>查看原参考视频</summary><ReferencePlayer label="原参考视频" src={`/api/remix/jobs/${encodeURIComponent(job.id)}/reference`}/></details>
          {job.transcript && <details><summary>参考视频文字材料</summary><p className="ip-summary">{job.transcript}</p></details>}
          <details className="reference-extracted"><summary>提取画面{job.frames?.length ? `（${job.frames.length} 张）` : ""}</summary>{job.frames?.length ? <div className="reference-frames">{job.frames.map(frame => <figure key={frame.index}><a href={frame.url} target="_blank" rel="noreferrer"><img src={frame.url} alt={`参考视频 ${timestamp(frame.time)} 的画面`} loading="lazy"/></a><figcaption>{timestamp(frame.time)}</figcaption></figure>)}</div> : <p className="muted">尚未获得可展示的提取画面，请查看任务状态。</p>}</details>
        </section>
        {replacementMode && <ReferenceReplacement key={job.id} job={job} active={active} onAuthError={onAuthError} onChange={updated => { if (latestJob.current?.id !== updated.id) return; setJob(previous => previous && previous.version > updated.version ? previous : updated); setJobs(previous => previous.map(value => value.id === updated.id && value.version <= updated.version ? updated : value)); }} />}
        {legacyReadOnly && <section className="panel"><h2>历史参考改编</h2><p className="muted">此旧制作流程已退役。已有口播稿、方案、制作记录和成片保留；新制作可使用云端复刻或 AI 剪辑。</p>{job.analysis && <><h3>参考分析</h3><p className="ip-summary">{job.analysis}</p></>}{job.own_script && <><h3>已有口播稿</h3><p className="ip-summary">{job.own_script}</p></>}<details onToggle={event => { if (event.currentTarget.open && planHistory === null) void loadPlanHistory(); }}><summary>历史方案</summary>{planHistoryLoading && <p>正在读取…</p>}{planHistoryError && <p role="alert">{planHistoryError}</p>}{planHistory?.map(value => <details key={value.version}><summary>版本 {value.version}</summary><p>{value.analysis}</p><p>{value.own_script}</p></details>)}</details></section>}
        {!replacementMode && !legacyReadOnly && <>
        <ReferenceGeneration job={job} active={active} onAuthError={onAuthError} onChange={updated => { if (latestJob.current?.id !== updated.id) return; setJob(previous => previous && previous.version > updated.version ? previous : updated); setJobs(previous => previous.map(value => value.id === updated.id && value.version <= updated.version ? updated : value)); }} />
        {job.status !== "running" && <details ref={handoffRef} className="panel reference-analysis-handoff"><summary>{hasPlan ? "让 WorkBuddy 调整分析与方案" : "使用 WorkBuddy 分析"}</summary><p className="muted">{awaitingProgress ? "先继续查看制作进度，确认上次结果后再调整方案或更换素材。" : "复制指令并发送给已连接的 WorkBuddy，分析与改编方案会回到此任务。"}</p><button className="secondary" disabled={awaitingProgress} onClick={() => void copy()}>复制分析指令</button><details className="reference-instruction-details"><summary>查看分析指令</summary><textarea className="reference-instruction" aria-label="参考视频分析指令" ref={promptRef} readOnly rows={3} value={instruction(job)}/></details></details>}
        {(job.analysis || job.own_script || job.segments?.length) ? <details className="panel reference-manual-plan"><summary>完整方案与手动制作</summary>{job.analysis && <><h3>参考分析</h3><p className="ip-summary">{job.analysis}</p></>}{job.own_script && <><h3>自己的口播稿</h3><p className="ip-summary">{job.own_script}</p><button className="secondary" disabled={busy || job.status === "running"} onClick={() => onCreateVideo({script:job.own_script,title:`参考改编：${job.reference.name}`})}>用这段口播生成数字人</button></>}{job.segments?.length > 0 && <div className="reference-segments">{job.segments.map((segment,index) => <article key={index}><strong>{timestamp(segment.start)}–{timestamp(segment.end)} · {segment.role}</strong><p>{segment.adaptation}</p></article>)}</div>}<div className="reference-presenter"><h3>使用自己的画面和声音</h3>
          {job.presenter_job_id ? <p className="footnote">已关联数字人成片：{boundPresenter ? `${boundPresenter.avatar?.name || "数字人"} · ${boundPresenter.script.slice(0,40)}` : "已保存的数字人成片"}。{presenterMismatch ? "口播稿已改变，请重新制作并关联一致的成片。" : "请确认改编方案使用了这份素材。"}</p> : <p className="alert notice">尚未关联自己的成片，新口播稿还没有对应配音；若方案使用原参考视频，仍是原声音。要换成自己的讲述，请先制作并关联。</p>}
          {job.presenter_job_id && <button className="text-button" disabled={busy || job.status === "running" || awaitingProgress} onClick={() => void clearPresenter()}>取消关联</button>}
          <label htmlFor="reference-bind-presenter">选择与当前口播稿一致的已完成视频</label>
          <select id="reference-bind-presenter" value={bindingId} disabled={busy || job.status === "running" || awaitingProgress} onChange={event => setBindingId(event.target.value)}><option value="">选择数字人成片</option>{presenters.map(value => <option key={value.id} value={value.id} disabled={value.script !== job.own_script}>{value.avatar?.name || "数字人"} · {value.script.slice(0,32)}{value.script !== job.own_script ? "（口播稿不一致）" : ""}</option>)}</select>
          <div className="ip-actions"><button className="secondary" disabled={busy || job.status === "running" || awaitingProgress || !bindingMatches} onClick={() => void bindPresenter()}>使用这条数字人成片</button></div>
          {!presenters.some(value => value.script === job.own_script) && <p className="footnote">还没有口播稿完全一致的已完成视频。点击“用这段口播生成数字人”，制作完成后回到本页；素材列表会自动刷新。</p>}
        </div><p className="footnote">确认上方方案后再制作；需要修改时，请在 WorkBuddy 说明调整并保存新版。</p></details> : null}
        <details key={job.id} className="panel reference-plan-history" onToggle={event => { if (event.currentTarget.open && (planHistory === null || planHistoryVersion.current !== job.version)) void loadPlanHistory(); }}><summary>历史方案</summary>{planHistoryLoading && <p className="muted" role="status">正在读取历史方案…</p>}{planHistoryError && <div role="alert"><p>{planHistoryError}</p><button type="button" className="secondary" disabled={planHistoryLoading} onClick={() => void loadPlanHistory()}>重新读取历史方案</button></div>}{planHistory && (planHistory.length ? planHistory.map(value => <details key={value.version}><summary>版本 {value.version}</summary>{value.analysis && <><h3>参考分析</h3><p className="ip-summary">{value.analysis}</p></>}{value.own_script && <><h3>口播稿</h3><p className="ip-summary">{value.own_script}</p></>}</details>) : <p className="muted">还没有历史方案。</p>)}</details>
        </>}
        <details key={`records:${job.id}`} className="panel reference-execution-records"><summary>制作记录</summary>
          <TaskNumber label="任务编号" value={job.business_number || job.id}/>
          <ReferenceExecutionRecord current value={job}/>
          {(job.execution_history || []).map((value, index) => <ReferenceExecutionRecord key={value.execution_id || value.id || `history:${index}`} value={value}/>)}
        </details>
        {job.status === "succeeded" && <section className="panel"><h2>改编成片</h2><ReferencePlayer label="改编成片" src={`/api/remix/jobs/${encodeURIComponent(job.id)}/file?v=${job.version}`}/><FileDownloadLink className="secondary" fileUrl={`/api/remix/jobs/${encodeURIComponent(job.id)}/file?v=${job.version}`}>下载视频</FileDownloadLink>{onEditVideo && <button type="button" className="secondary" disabled={busy} onClick={() => void continueFinishedVideo("edit")}>{continuing === "edit" ? "正在准备剪辑…" : "继续剪辑"}</button>}{onPrepareVideo && <button type="button" className="primary" disabled={busy} onClick={() => void continueFinishedVideo("cover")}>{continuing === "cover" ? "正在准备标题封面…" : "标题封面"}</button>}</section>}
      </>}</div>}
      </div>
    </div>
    {!replacementMode && !legacyReadOnly && <details ref={settingsRef} className="panel reference-settings"><summary>高级视频合成设置</summary><p className="muted">需要使用已安装的视频合成组件时，可在这里指定路径。兼容版本为 Hypit {environment?.required_version || "0.3.1"}，遵循其许可。</p>{settings ? <form onSubmit={event => { event.preventDefault(); void saveSettings(); }}><fieldset disabled={busy || environmentBusy} className="ip-fieldset"><label htmlFor="remix-node">Node 程序路径</label><input id="remix-node" value={settings.node_executable} onChange={event => setSettings({...settings,node_executable:event.target.value})}/><label htmlFor="remix-hypit">Hypit CLI 入口文件</label><input id="remix-hypit" value={settings.hypit_entry} onChange={event => setSettings({...settings,hypit_entry:event.target.value})}/><label htmlFor="remix-chrome">浏览器程序路径</label><input id="remix-chrome" value={settings.chrome_path} onChange={event => setSettings({...settings,chrome_path:event.target.value})} placeholder="留空时使用准备环境下载的浏览器"/><div className="ip-actions"><button className="primary">保存设置并检查</button><button type="button" className="secondary" onClick={() => setSettings(null)}>取消</button></div></fieldset></form> : <div className="ip-actions"><button className="secondary" disabled={!config || busy || environmentBusy} onClick={() => setSettings(config ? {...config,chrome_path:config.chrome_path || ""} : null)}>编辑合成设置</button><button type="button" className="secondary" disabled={busy || environmentBusy} onClick={() => void runEnvironmentAction("check")}>{environmentBusy ? "正在检查…" : "检查环境"}</button></div>}</details>}
  </div>;
}
