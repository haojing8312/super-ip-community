import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { formatPoints } from "./points";
import { useCallback, useEffect, useId, useRef, useState } from "react";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudTaskConfirmation } from "./cloud-task-confirmation";
import { cloudPointsChanged } from "./cloud-media-api";
import MediaPreview, { AudioPreview } from "./MediaPreview";
import VoicePicker from "./generation/VoicePicker";
import AvatarSelection, { type AvatarType } from "./generation/AvatarSelection";
import GenerationStatus from "./generation/GenerationStatus";
import TaskNumber from "./TaskNumber";
import { importProductionAsset, productionApi, type ProductionAsset } from "./production-api";
import { formatTaskDuration, formatTaskTime } from "./task-history-api";
import {
  referenceGenerationApi as service, generationModelCode, generationSchema,
  generationRunning, generationUncertain, generationStateLabel,
  type GenerationBatch, type GenerationModel, type GenerationState, type ModelParameter,
  type NarrationState, type PresenterDirectory, type ReferenceJob, type ShotInput,
} from "./reference-generation-api";
import "./reference-generation.css";

type ShotDraft = ShotInput & { selected: boolean };
type Props = { job: ReferenceJob; active: boolean; onChange: (job: ReferenceJob) => void; onAuthError: (error: unknown) => void };
const families = [
  { code: "rh-minimax-t2v", label: "MiniMax H3 · 工作流" },
  { code: "rh-minimax-i2v", label: "MiniMax H3 · 图片引导工作流" },
  { code: "rh-seedance2-t2v", label: "Seedance" },
  { code: "rh-minimax-h3-t2v", label: "MiniMax H3 · 标准版" },
];
const unresolvedKey = (id: string, kind: string) => `superip:reference-generation:${id}:${kind}`;
function readPending(id: string, kind: string) {
  try { return localStorage.getItem(unresolvedKey(id, kind)) || ""; } catch { return ""; }
}
function readScript(job: ReferenceJob): string {
  try { const saved = JSON.parse(localStorage.getItem(unresolvedKey(job.id, "script")) || "null"); if (saved && typeof saved.text === "string") return saved.text; } catch { /* Keep the saved server text available. */ }
  return job.own_script;
}
function savePending(id: string, kind: string, value: string) {
  try { localStorage.setItem(unresolvedKey(id, kind), value); }
  catch { throw new Error("无法保存本次提交状态，请检查本机存储后重试。"); }
}
function initialDraft(job: ReferenceJob): { model: string; shots: ShotDraft[] } {
  try {
    const saved = JSON.parse(localStorage.getItem(unresolvedKey(job.id, "draft")) || "null");
    if (saved && typeof saved.model === "string" && Array.isArray(saved.shots) && saved.shots.every((shot: Partial<ShotDraft>) => typeof shot.id === "string" && typeof shot.prompt === "string" && typeof shot.duration_seconds === "number" && typeof shot.selected === "boolean")) return saved;
  } catch { /* The server plan remains available if local draft storage is unavailable. */ }
  return { model: job.generation_plan?.model_code || "", shots: planDraft(job) };
}
function planDraft(job: ReferenceJob): ShotDraft[] {
  const plan = job.generation_plan?.shots;
  return plan?.length ? plan.map(shot => ({ ...shot, selected: false })) : (job.segments || []).map((segment, index) => ({ id: `shot-${index + 1}`, prompt: segment.adaptation, duration_seconds: Math.max(1, Number((segment.end - segment.start).toFixed(2))), parameters: {}, assets: [], selected: false }));
}
function stateBatches(state: GenerationState | null) {
  const unique = new Map<string, GenerationBatch>();
  for (const batch of state?.history || []) unique.set(batch.id, batch);
  if (state?.batch) unique.set(state.batch.id, state.batch);
  return [...unique.values()].sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""));
}
function completedBatch(batch: GenerationBatch) { return batch.shots?.some(shot => shot.status === "succeeded" && shot.file_url); }
function acceptedBatch(batch: GenerationBatch) {
  return Boolean(batch.confirmed_at) || ["queued", "running", "succeeded", "failed", "partial", "partially_succeeded", "cancelled", "rejected", "not_submitted"].includes(batch.status);
}
function parameterEntries(model?: GenerationModel): [string, ModelParameter][] {
  return Object.entries(generationSchema(model).properties || {}).filter(([key, field]) => !["prompt", "duration", "duration_seconds", "durationSeconds", "assets"].includes(key) && (field.enum?.length || ["string", "number", "integer", "boolean"].includes(field.type || "")));
}
function ParameterControl({ name, field, value, onChange }: { name: string; field: ModelParameter; value: string | number | boolean | undefined; onChange: (value: string | number | boolean | undefined) => void }) {
  const label = field.title || (name === "aspectIndex" ? "画面比例" : name);
  const aspectLabels: Record<string, string> = { "1": "1:1", "2": "3:4", "3": "4:3", "4": "9:16", "5": "16:9", "6": "跟随图片" };
  const choiceLabel = (item: string | number | boolean) => name === "aspectIndex" ? (aspectLabels[String(item)] || String(item)) : String(item);
  if (field.enum?.length) return <label>{label}<select aria-label={label} value={String(value ?? field.default ?? "")} onChange={event => onChange(event.target.value === "" ? undefined : field.enum!.find(item => String(item) === event.target.value) ?? event.target.value)}><option value="">使用默认值</option>{field.enum.map(item => <option key={String(item)} value={String(item)}>{choiceLabel(item)}</option>)}</select></label>;
  if (field.type === "boolean") return <label className="reference-generation-check"><input type="checkbox" checked={Boolean(value ?? field.default ?? false)} onChange={event => onChange(event.target.checked)} />{label}</label>;
  return <label>{label}<input type={field.type === "number" || field.type === "integer" ? "number" : "text"} min={field.minimum} max={field.maximum} step={field.type === "integer" ? 1 : "any"} value={String(value ?? field.default ?? "")} onChange={event => onChange(field.type === "number" || field.type === "integer" ? Number(event.target.value) : event.target.value)} />{field.description && <small>{field.description}</small>}</label>;
}

export default function ReferenceGeneration(props: Props) { return <GenerationForJob key={props.job.id} {...props} />; }
function GenerationForJob({ job, active, onChange, onAuthError }: Props) {
  const id = useId();
  const confirm = useConfirmDialog(active);
  const [initial] = useState(() => initialDraft(job));
  const [modelCode, setModelCode] = useState(initial.model);
  const [shots, setShots] = useState<ShotDraft[]>(initial.shots);
  const [scriptDraft, setScriptDraft] = useState(() => readScript(job));
  const scriptBase = useRef(job.own_script);
  const [models, setModels] = useState<GenerationModel[]>([]);
  const [state, setState] = useState<GenerationState | null>(null);
  const [directory, setDirectory] = useState<PresenterDirectory | null>(null);
  const [imageAssets, setImageAssets] = useState<ProductionAsset[]>([]);
  const [narration, setNarration] = useState<NarrationState | null>(null);
  const [pending, setPending] = useState(() => readPending(job.id, "pending"));
  const [narrationPending, setNarrationPending] = useState(() => readPending(job.id, "narration-pending"));
  const [presenterMode, setPresenterMode] = useState<"none" | "completed" | "new">(job.presenter_job_id ? "completed" : "none");
  const [completedId, setCompletedId] = useState(job.presenter_job_id || "");
  const [avatarId, setAvatarId] = useState("");
  const [avatarType, setAvatarType] = useState<AvatarType>("avatar");
  const [voiceId, setVoiceId] = useState("");
  const [composeBatchId, setComposeBatchId] = useState("");
  const [search, setSearch] = useState("");
  const [narrationSearch, setNarrationSearch] = useState("");
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useScopedError();
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [busy, setBusy] = useState("");
  const mounted = useRef(true);
  const visible = useRef(active); visible.current = active;
  const latestJob = useRef(job); latestJob.current = job;
  const locked = useRef(false);
  const imageVersion = useRef(0);
  const change = useRef(onChange); change.current = onChange;
  const auth = useRef(onAuthError); auth.current = onAuthError;
  const confirmation = useRef<AbortController | null>(null);
  const consentVersion = useRef<number | null>(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; confirmation.current?.abort(); }; }, []);
  useEffect(() => { if (!active || (consentVersion.current !== null && consentVersion.current !== job.version)) confirmation.current?.abort(); }, [active, job.version]);
  const fail = useCallback((reason: unknown) => {
    if (!mounted.current) return;
    if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current(reason);
    else setError(reason instanceof Error ? reason : "操作未完成，请重试。");
  }, []);
  const applyState = useCallback((value: GenerationState) => {
    if (!mounted.current) return;
    setState(value);
    const saved = readPending(job.id, "pending");
    const batch = stateBatches(value).find(item => item.id === saved);
    if (batch && acceptedBatch(batch) && !generationUncertain(batch.status)) {
      try { localStorage.removeItem(unresolvedKey(job.id, "pending")); setPending(""); } catch { /* Keep the guard when durable storage cannot be updated. */ }
    }
  }, [job.id]);
  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    const loadedImageVersion = imageVersion.current;
    const results = await Promise.allSettled([service.models(), service.state(job.id), service.presenters(), service.narration(job.id), productionApi.assets()]);
    if (!mounted.current) return;
    const [catalog, generation, presenters, narrationState, images] = results;
    const failures: unknown[] = [];
    if (catalog.status === "fulfilled") setModels(catalog.value.models || []); else failures.push(catalog.reason);
    if (generation.status === "fulfilled") applyState(generation.value); else failures.push(generation.reason);
    if (presenters.status === "fulfilled") setDirectory(presenters.value); else failures.push(presenters.reason);
    if (images.status === "fulfilled") {
      if (loadedImageVersion === imageVersion.current) setImageAssets(images.value.items.filter(item => item.kind === "image"));
    } else failures.push(images.reason);
    if (narrationState.status === "fulfilled") {
      setNarration(narrationState.value);
      if (narrationState.value.job?.version > latestJob.current.version) change.current(narrationState.value.job);
      const unresolvedRequest = narrationState.value.unresolved_request_id;
      if (unresolvedRequest) {
        setNarrationPending(current => current || unresolvedRequest);
        try { if (!readPending(job.id, "narration-pending")) savePending(job.id, "narration-pending", unresolvedRequest); } catch { /* The server record still keeps the original request recoverable. */ }
      }
    } else failures.push(narrationState.reason);
    setLoadError(failures.length ? "部分制作信息暂时无法读取，请重新加载。" : "");
    for (const reason of failures) if (reason instanceof ApiError && isAuthenticationError(reason)) auth.current(reason);
    if (!silent) setLoading(false);
  }, [job.id, applyState]);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll(first: boolean) { await load(!first); if (!cancelled) timer = setTimeout(() => void poll(false), 5000); }
    void poll(true);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [active, load]);
  useEffect(() => {
    if (shots.length || !job.segments?.length) return;
    setShots(planDraft(job));
  }, [job.segments, shots.length, job]);
  useEffect(() => {
    try { localStorage.setItem(unresolvedKey(job.id, "draft"), JSON.stringify({ model: modelCode, shots })); }
    catch { /* Draft saving never submits or changes a paid task. */ }
  }, [job.id, modelCode, shots]);
  useEffect(() => {
    const before = scriptBase.current;
    setScriptDraft(current => current === before ? job.own_script : current);
    scriptBase.current = job.own_script;
  }, [job.own_script]);
  useEffect(() => {
    try { localStorage.setItem(unresolvedKey(job.id, "script"), JSON.stringify({ text: scriptDraft })); } catch { /* A storage failure never discards the editor. */ }
  }, [job.id, scriptDraft]);

  const batches = stateBatches(state);
  const selectedModel = models.find(model => generationModelCode(model) === modelCode);
  const selectedShots = shots.filter(shot => shot.selected);
  const unresolved = batches.filter(batch => generationUncertain(batch.status) || batch.shots?.some(shot => generationUncertain(shot.status)));
  const working = batches.some(batch => generationRunning(batch.status) || batch.shots?.some(shot => generationRunning(shot.status)));
  const generationBlocked = Boolean(pending || unresolved.length || working);
  const narrationJobs = [narration?.audio_job, narration?.avatar_job].filter(Boolean);
  const narrationWorking = narrationJobs.some(value => generationRunning(value?.status) || generationUncertain(value?.status));
  const audioReady = narration?.audio_job?.status === "succeeded";
  const ownPresenterReady = Boolean(job.presenter_job_id && job.presenter_script === job.own_script && !job.presenter_stale && !narration?.presenter_stale);
  const analysisRunning = job.analysis_run?.status === "running";
  const eligibleBatches = batches.filter(batch => batch.plan_current !== false && completedBatch(batch));
  const chosenBatch = eligibleBatches.find(batch => batch.id === composeBatchId) || eligibleBatches[0];
  const parameterFields = parameterEntries(selectedModel);
  const imageChoices = [...new Map([...imageAssets, ...(directory?.avatars.filter(item => item.kind === "avatar_image") || [])].map(item => [item.id, item])).values()];
  const durationField = generationSchema(selectedModel).properties?.durationSeconds || generationSchema(selectedModel).properties?.duration;
  const scriptDirty = scriptDraft !== job.own_script;
  const validShots = selectedShots.every(shot => shot.prompt.trim() && Number.isFinite(shot.duration_seconds) && shot.duration_seconds > 0
    && (modelCode !== "rh-minimax-i2v" || shot.assets.some(asset => asset.slot === "image" && imageChoices.some(item => item.id === asset.asset_id)))
    && (!durationField?.enum?.length || durationField.enum.some(value => Number(value) === shot.duration_seconds))
    && (durationField?.minimum === undefined || shot.duration_seconds >= durationField.minimum)
    && (durationField?.maximum === undefined || shot.duration_seconds <= durationField.maximum));
  const updateShot = (shotId: string, patch: Partial<ShotDraft>) => setShots(items => items.map(item => item.id === shotId ? { ...item, ...patch } : item));

  async function uploadShotImage(shotId: string, file: File) {
    if (locked.current || generationBlocked || !active) return;
    locked.current = true; setBusy("image-upload"); setError("");
    try {
      const result = await importProductionAsset(file, "image", file.name.replace(/\.[^.]+$/, ""));
      if (!mounted.current) return;
      imageVersion.current += 1;
      setImageAssets(items => [...items.filter(item => item.id !== result.asset.id), result.asset]);
      updateShot(shotId, { assets: [{ slot: "image", asset_id: result.asset.id }] });
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }

  async function analyze() {
    if (locked.current || analysisRunning) return;
    locked.current = true; setBusy("analyze"); setError(""); setNotice("");
    try { const result = await service.analyze(job.id, latestJob.current.version); if (mounted.current) change.current(result.job); }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function generate() {
    if (locked.current || scriptDirty || generationBlocked || !selectedModel?.enabled || !selectedShots.length || !active) return;
    if (selectedShots.some(shot => !shot.prompt.trim() || !Number.isFinite(shot.duration_seconds) || shot.duration_seconds <= 0)) { setError("请填写所选镜头的画面描述和有效时长。"); return; }
    locked.current = true; setBusy("quote"); setError(""); setNotice("");
    const version = latestJob.current.version;
    try {
      const response = await service.quote(job.id, { expected_version: version, request_id: crypto.randomUUID(), model_code: modelCode, shots: selectedShots.map(({ selected: _selected, ...shot }) => ({ ...shot, prompt: shot.prompt.trim() })) });
      const batch = response.batch;
      if (!batch?.id || !batch.quote?.id || !Number.isInteger(response.job_version) || !Number.isFinite(Number(batch.quote.points)) || Number(batch.quote.points) < 0 || response.available_points == null) throw new Error("暂时无法读取生成信息，请稍后重试。");
      applyState(response);
      if (!mounted.current || !visible.current || latestJob.current.version > response.job_version) return;
      const quotedVersion = response.job_version;
      consentVersion.current = quotedVersion;
      if (latestJob.current.version < quotedVersion) { latestJob.current = { ...latestJob.current, version: quotedVersion }; change.current(latestJob.current); }
      const controller = new AbortController(); confirmation.current = controller;
      const accepted = await confirm({ ...cloudTaskConfirmation({ operation: "video_generate", quote: batch.quote, availablePoints: response.available_points, shotCount: selectedShots.length, durationSeconds: selectedShots.reduce((sum, shot) => sum + shot.duration_seconds, 0) }), signal: controller.signal });
      if (!accepted || controller.signal.aborted || !mounted.current || !visible.current || latestJob.current.version !== quotedVersion) return;
      savePending(job.id, "pending", batch.id); setPending(batch.id);
      setBusy("submit");
      const submitted = await service.submit(job.id, batch.id, batch.quote.points);
      applyState(submitted); cloudPointsChanged();
      if (mounted.current) { setShots(items => items.map(item => ({ ...item, selected: false }))); setNotice("镜头已提交生成，完成后可在下方预览。"); }
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function recover(batchId: string) {
    if (locked.current) return;
    locked.current = true; setBusy(`recover:${batchId}`); setError("");
    try { applyState(await service.recover(job.id, batchId)); cloudPointsChanged(); }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function bind() {
    if (locked.current || !completedId) return;
    locked.current = true; setBusy("bind"); setError("");
    try { const result = await service.bindPresenter(job.id, latestJob.current.version, completedId); if (mounted.current) change.current(result.job); }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function generateNarration(stage: "audio" | "avatar") {
    if (locked.current || scriptDirty || narrationPending || narrationWorking || !active) return;
    locked.current = true; setBusy(`narration:${stage}`); setError(""); setNotice("");
    const version = latestJob.current.version;
    try {
      const requestId = crypto.randomUUID();
      const result = await service.narrationQuote(job.id, { expected_version: version, request_id: requestId, stage, ...(stage === "audio" ? { voice_asset_id: voiceId } : { avatar_asset_id: avatarId }) });
      if (result.request_id !== requestId || !result.quote?.id || !Number.isFinite(Number(result.quote.points)) || Number(result.quote.points) < 0 || result.available_points == null) throw new Error("暂时无法读取生成信息，请稍后重试。");
      if (!mounted.current || !visible.current || latestJob.current.version !== version) return;
      consentVersion.current = version;
      const controller = new AbortController(); confirmation.current = controller;
      const accepted = await confirm({ ...cloudTaskConfirmation({ operation: result.quote.operation, quote: result.quote, availablePoints: result.available_points, text: stage === "audio" ? job.own_script : undefined }), signal: controller.signal });
      if (!accepted || controller.signal.aborted || !mounted.current || !visible.current || latestJob.current.version !== version) return;
      savePending(job.id, "narration-pending", requestId); setNarrationPending(requestId);
      const submitted = await service.narrationSubmit(job.id, requestId, result.quote.id, result.quote.points);
      if (!submitted.cloud_job?.id || (submitted.cloud_job.request_id || submitted.cloud_job.requestId) !== requestId) throw new Error("提交结果尚未确认，请先查看上次任务。");
      if (mounted.current) change.current(submitted.job);
      localStorage.removeItem(unresolvedKey(job.id, "narration-pending")); if (mounted.current) setNarrationPending("");
      cloudPointsChanged(); await load(true);
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function recoverNarration(requestId = narrationPending) {
    if (locked.current || !requestId) return;
    locked.current = true; setBusy("narration:recover"); setError("");
    try {
      const result = await service.narrationRecover(job.id, requestId);
      if (mounted.current) { setNarration(result); change.current(result.job); }
      if ((result.cloud_job?.id && (result.cloud_job.request_id || result.cloud_job.requestId) === requestId) || (["cancelled", "rejected", "not_submitted"].includes(result.status || "") && result.request_id === requestId)) {
        if (readPending(job.id, "narration-pending") === requestId) localStorage.removeItem(unresolvedKey(job.id, "narration-pending"));
        if (mounted.current) setNarrationPending(current => current === requestId ? "" : current);
      }
      cloudPointsChanged();
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function compose() {
    if (locked.current || scriptDirty || (!chosenBatch && (presenterMode === "none" || !ownPresenterReady)) || job.status === "running" || (presenterMode !== "none" && !ownPresenterReady)) return;
    locked.current = true; setBusy("compose"); setError(""); setNotice("");
    try {
      const result = await service.compose(job.id, { expected_version: latestJob.current.version, batch_id: chosenBatch?.id, include_presenter: presenterMode !== "none" });
      if (mounted.current) { change.current(result.job); setNotice("已开始合成视频，完成后可在本页预览。"); }
    } catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function saveScript() {
    if (locked.current || !scriptDirty || !scriptDraft.trim() || job.presenter_job_id) return;
    locked.current = true; setBusy("script"); setError("");
    try { const result = await service.saveScript(job.id, latestJob.current.version, scriptDraft.trim()); if (mounted.current) { setScriptDraft(result.job.own_script); change.current(result.job); setNotice("口播稿已保存，旧镜头与数字人记录会保留。请按新稿检查和生成需要的内容。"); } }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function clearPresenter() {
    if (locked.current || !job.presenter_job_id) return;
    const version = job.version;
    if (!await confirm({ title: "取消数字人关联？", message: "现有数字人视频会保留。修改口播稿后，需要重新选择文案一致的视频或生成新口播。", confirmLabel: "取消关联", cancelLabel: "保留关联" }) || latestJob.current.version !== version) return;
    locked.current = true; setBusy("clear-presenter"); setError("");
    try { const result = await service.clearPresenter(job.id, version); if (mounted.current) { change.current(result.job); setCompletedId(""); setPresenterMode("none"); } }
    catch (reason) { fail(reason); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }

  const query = search.trim().toLocaleLowerCase();
  const visibleBatches = batches.filter(batch => !query || [batch.business_number, batch.id, batch.request_id, batch.model_code, ...batch.shots.flatMap(shot => [shot.id, shot.job_id, shot.cloud_job_id, shot.cloud_task_id, shot.task_id, shot.prompt])].some(value => value?.toLocaleLowerCase().includes(query)));
  const narrationQuery = narrationSearch.trim().toLocaleLowerCase();
  const visibleNarrations = (narration?.history || []).filter(record => !narrationQuery || [record.business_number, record.id, record.cloud_job_id, record.request_id].some(value => value?.toLocaleLowerCase().includes(narrationQuery)));
  return <section className="panel reference-generation" aria-label="从参考到成片">
    <ol className="reference-generation-steps" aria-label="制作步骤"><li>1 参考分析</li><li>2 生成镜头</li><li>3 口播与数字人</li><li>4 合成视频</li></ol>
    {error && <p className="alert error" role="alert">{error}</p>}{notice && <p className="alert notice" role="status">{notice}</p>}
    {loadError && <div className="reference-generation-feedback" role="alert"><span>{loadError}</span><button type="button" className="secondary" disabled={loading || Boolean(busy)} onClick={() => void load()}>重新加载</button></div>}
    <section className="reference-generation-stage">
      <div className="reference-generation-heading"><div><span className="reference-generation-step">01</span><h2>分析参考视频</h2></div><button type="button" className="secondary" disabled={Boolean(busy) || analysisRunning || job.status === "running"} onClick={() => void analyze()}>{analysisRunning || busy === "analyze" ? "正在分析…" : job.analysis ? "重新分析参考" : "分析并生成改编方案"}</button></div>
      {analysisRunning && <p className="muted" role="status">正在分析画面、结构和改编要求，完成后会保存在此任务。</p>}
      {job.analysis_run?.error?.message && <p className="alert error" role="alert">{job.analysis_run.error.message}</p>}
      {job.analysis_run && <TaskNumber label="分析编号" value={job.analysis_run.id} />}
      {(job.analysis || job.own_script) && <details><summary>查看分析与改编稿</summary>{job.analysis && <p className="ip-summary">{job.analysis}</p>}{job.own_script && <><h3>自己的口播稿</h3><p className="ip-summary">{job.own_script}</p></>}</details>}
      {job.own_script && <details className="reference-generation-script"><summary>修改自己的口播稿</summary><label htmlFor={`${id}-script`}>口播稿</label><textarea id={`${id}-script`} rows={6} value={scriptDraft} disabled={Boolean(busy) || analysisRunning || job.status === "running"} onChange={event => setScriptDraft(event.target.value)} />{job.presenter_job_id && <div className="reference-generation-feedback"><span>修改前请先取消当前数字人关联，已有视频会保留。</span><button type="button" className="secondary" disabled={Boolean(busy) || job.status === "running"} onClick={() => void clearPresenter()}>取消数字人关联</button></div>}<div className="reference-generation-actions"><button type="button" className="secondary" disabled={Boolean(busy) || analysisRunning || !scriptDirty || !scriptDraft.trim() || Boolean(job.presenter_job_id)} onClick={() => void saveScript()}>保存口播稿</button>{scriptDirty && <button type="button" className="text-button" disabled={Boolean(busy)} onClick={() => setScriptDraft(job.own_script)}>放弃修改</button>}</div></details>}
      {scriptDirty && <p className="footnote" role="status">口播稿有未保存的修改，请先保存或放弃修改再生成。</p>}
      {!job.segments?.length && !analysisRunning && <p className="muted">先生成改编方案，再选择需要生成的镜头。也可以继续使用下方 WorkBuddy 分析入口。</p>}
    </section>
    <section className="reference-generation-stage">
      <div className="reference-generation-heading"><div><span className="reference-generation-step">02</span><h2>生成镜头</h2></div>{job.segments?.length > 0 && <button type="button" className="text-button" disabled={Boolean(busy) || generationBlocked} onClick={async () => { if (shots.length && !await confirm({ title: "重新载入镜头？", message: "将用当前改编方案替换此处尚未生成的镜头编辑，已有生成结果会保留。", confirmLabel: "载入当前方案", cancelLabel: "继续编辑" })) return; setShots(planDraft(job)); }}>从当前方案载入镜头</button>}</div>
      <label htmlFor={`${id}-model`}>视频模型</label><select id={`${id}-model`} value={modelCode} disabled={Boolean(busy) || generationBlocked} onChange={event => { setModelCode(event.target.value); setShots(items => items.map(shot => ({ ...shot, parameters: {}, assets: [] }))); }}><option value="">选择视频模型</option>{families.map(family => { const model = models.find(value => generationModelCode(value) === family.code); return <option key={family.code} value={family.code} disabled={!model?.enabled}>{family.label}{!model?.enabled ? " · 尚未开放" : ""}</option>; })}</select>
      <div className="reference-generation-availability">{families.map(family => { const model = models.find(value => generationModelCode(value) === family.code); return !model?.enabled ? <p className="footnote" key={family.code}>{family.label}：{loading ? "正在读取可用状态…" : model?.unavailableReason || "当前账号尚未开放。"}</p> : null; })}</div>
      {shots.length ? <div className="reference-generation-shots">{shots.map((shot, index) => <article className={`reference-generation-shot${shot.selected ? " is-selected" : ""}`} key={shot.id}>
        <label className="reference-generation-check"><input type="checkbox" checked={shot.selected} disabled={Boolean(busy) || generationBlocked} onChange={event => updateShot(shot.id, { selected: event.target.checked })} />镜头 {index + 1}</label>
        <label htmlFor={`${id}-${shot.id}-prompt`}>画面描述</label><textarea id={`${id}-${shot.id}-prompt`} rows={3} value={shot.prompt} disabled={Boolean(busy) || generationBlocked} onChange={event => updateShot(shot.id, { prompt: event.target.value })} />
        <label htmlFor={`${id}-${shot.id}-duration`}>时长（秒）</label>{durationField?.enum?.length ? <select id={`${id}-${shot.id}-duration`} value={String(shot.duration_seconds)} disabled={Boolean(busy) || generationBlocked} onChange={event => updateShot(shot.id, { duration_seconds: Number(event.target.value) })}>{!durationField.enum.some(value => Number(value) === shot.duration_seconds) && <option value={String(shot.duration_seconds)} disabled>{shot.duration_seconds} 秒 · 请选择模型支持的时长</option>}{durationField.enum.map(value => <option key={String(value)} value={String(value)}>{String(value)} 秒</option>)}</select> : <input id={`${id}-${shot.id}-duration`} type="number" min={durationField?.minimum ?? 1} max={durationField?.maximum} step={durationField?.type === "integer" ? 1 : "any"} value={shot.duration_seconds} disabled={Boolean(busy) || generationBlocked} onChange={event => updateShot(shot.id, { duration_seconds: Number(event.target.value) })} />}
        {modelCode === "rh-minimax-i2v" && <div className="reference-generation-image"><label>首帧图片<select aria-label={`镜头 ${index + 1} 首帧图片`} value={shot.assets.find(asset => asset.slot === "image")?.asset_id || ""} disabled={Boolean(busy) || generationBlocked} onChange={event => updateShot(shot.id, { assets: event.target.value ? [{ slot: "image", asset_id: event.target.value }] : [] })}><option value="">选择图片</option>{imageChoices.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label>添加图片<input type="file" aria-label={`镜头 ${index + 1} 添加首帧图片`} accept="image/png,image/jpeg,image/webp" disabled={Boolean(busy) || generationBlocked} onChange={event => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ""; if (file) void uploadShotImage(shot.id, file); }} /></label></div>}
        {parameterFields.length > 0 && <details><summary>高级设置</summary><fieldset disabled={Boolean(busy) || generationBlocked} className="reference-generation-parameters">{parameterFields.map(([name, field]) => <ParameterControl key={name} name={name} field={field} value={shot.parameters[name]} onChange={value => { const parameters = { ...shot.parameters }; if (value === undefined) delete parameters[name]; else parameters[name] = value; updateShot(shot.id, { parameters }); }} />)}</fieldset></details>}
      </article>)}</div> : <p className="muted">改编方案中的镜头会显示在这里。</p>}
      {generationBlocked && <p className="footnote" role="status">{working ? "所选镜头正在生成，已完成的镜头会保留。" : "上次提交的状态尚未确认，请先查询原任务，避免重复生成。"}</p>}
      {pending && !batches.some(batch => batch.id === pending) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recover(pending)}>查询上次镜头生成</button>}
      <div className="reference-generation-actions"><button type="button" className="primary" disabled={Boolean(busy) || scriptDirty || loading || Boolean(loadError) || !selectedModel?.enabled || !selectedShots.length || !validShots || generationBlocked} onClick={() => void generate()}>{busy === "quote" ? "正在读取生成信息…" : busy === "submit" ? "正在提交…" : "生成镜头"}</button><span className="footnote">已选 {selectedShots.length} 个镜头 · {selectedShots.reduce((sum, shot) => sum + (Number.isFinite(shot.duration_seconds) ? shot.duration_seconds : 0), 0).toLocaleString("zh-CN", { maximumFractionDigits: 2 })} 秒</span></div>
      {batches.length > 0 && <details open className="reference-generation-results"><summary>镜头与生成记录</summary><input type="search" aria-label="搜索镜头生成记录" placeholder="镜头描述、任务或云端编号" value={search} onChange={event => setSearch(event.target.value)} />{visibleBatches.map(batch => <article className="reference-generation-batch" key={batch.id}>
        <div className="reference-generation-heading"><strong>{models.find(model => generationModelCode(model) === batch.model_code)?.name || families.find(family => family.code === batch.model_code)?.label || "视频镜头"}</strong><span className="status-tag">{generationStateLabel(batch.status)}</span></div><TaskNumber label="生成编号" value={batch.business_number || batch.id} />
        {(pending === batch.id || generationUncertain(batch.status) || batch.shots.some(shot => generationUncertain(shot.status))) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recover(batch.id)}>查询原生成任务</button>}
        {batch.error?.message && <p className="alert error">{batch.error.message}</p>}
        <div className="reference-generation-result-grid">{batch.shots.map((shot, index) => <div key={shot.id} className="reference-generation-result"><strong>镜头 {index + 1} · {generationStateLabel(shot.status)}</strong><p>{shot.prompt}</p>{shot.file_url && shot.status === "succeeded" && <MediaPreview src={shot.file_url} controls preload="metadata" aria-label={`镜头 ${index + 1}预览`} />}{generationRunning(shot.status) && <progress aria-label={`镜头 ${index + 1}生成中`} />}<TaskNumber label="云端编号" value={shot.job_id || shot.cloud_job_id || shot.cloud_task_id || shot.task_id} />{shot.started_at && <p className="footnote">开始：{formatTaskTime(shot.started_at)}</p>}{shot.finished_at && <p className="footnote">结束：{formatTaskTime(shot.finished_at)}</p>}{typeof shot.elapsed_seconds === "number" && <p className="footnote">实际耗时：{formatTaskDuration(shot.elapsed_seconds)}</p>}{shot.status === "succeeded" && (shot.final_points ?? shot.billing?.finalPoints) != null && <p className="footnote">实际花费 {formatPoints(shot.final_points ?? shot.billing?.finalPoints)} 积分</p>}{shot.error?.message && <p className="alert error">{shot.error.message}</p>}</div>)}</div>
      </article>)}{!visibleBatches.length && <p className="muted">没有匹配的生成记录。</p>}</details>}
    </section>
    <section className="reference-generation-stage">
      <div className="reference-generation-heading"><div><span className="reference-generation-step">03</span><h2>口播与数字人（可选）</h2></div></div>
      <label htmlFor={`${id}-presenter-mode`}>口播方式</label><select id={`${id}-presenter-mode`} value={presenterMode} disabled={Boolean(busy) || job.status === "running"} onChange={event => setPresenterMode(event.target.value as typeof presenterMode)}><option value="none">不添加口播</option><option value="completed">使用已有数字人成片</option><option value="new">用已有形象和声音生成新口播</option></select>
      {presenterMode === "none" && <p className="footnote">合成时保留生成镜头原有的声音，不会自动朗读改编口播稿。</p>}
      {presenterMode === "completed" && <><label htmlFor={`${id}-completed`}>选择数字人成片</label><select id={`${id}-completed`} value={completedId} disabled={Boolean(busy)} onChange={event => setCompletedId(event.target.value)}><option value="">选择已完成的视频</option>{directory?.completed.map(value => <option key={value.id} value={value.id} disabled={value.script !== job.own_script}>{value.name}{value.script !== job.own_script ? " · 口播稿不一致" : ""}</option>)}</select><button type="button" className="secondary" disabled={Boolean(busy) || !completedId || (completedId === job.presenter_job_id && !job.presenter_stale) || !directory?.completed.some(value => value.id === completedId && value.script === job.own_script)} onClick={() => void bind()}>使用这条数字人成片</button>{directory && !directory.completed.some(value => value.script === job.own_script) && <p className="footnote">还没有与当前口播稿一致的视频，可选择已有形象和声音生成。</p>}</>}
      {presenterMode === "new" && <><div className="reference-generation-input-grid"><AvatarSelection assets={directory?.avatars || []} value={avatarId} type={avatarType} active={active}
        disabled={Boolean(busy) || narrationWorking || Boolean(narrationPending)} onChange={setAvatarId} onTypeChange={type => { setAvatarType(type); setAvatarId(""); }} />
        <VoicePicker assets={(directory?.voices || []).flatMap(value => { const id = value.voice_asset_id || value.id; return id ? [{ ...value, id, kind: "voice" as const, name: value.name || "声音" }] : []; })} value={voiceId} onChange={setVoiceId} active={active} disabled={Boolean(busy) || narrationWorking || Boolean(narrationPending)} /></div>
        {job.own_script ? <details><summary>本次口播稿</summary><p className="ip-summary">{job.own_script}</p></details> : <p className="muted">先完成参考分析，生成自己的口播稿。</p>}
        <div className="reference-generation-actions"><button type="button" className="secondary" disabled={Boolean(busy) || scriptDirty || !job.own_script || !voiceId || narrationWorking || Boolean(narrationPending)} aria-busy={busy === "narration:audio"} onClick={() => void generateNarration("audio")}>{busy === "narration:audio" ? "正在准备生成声音…" : generationRunning(narration?.audio_job?.status) ? "正在生成声音…" : "生成声音"}</button><button type="button" className="primary" disabled={Boolean(busy) || scriptDirty || !audioReady || !avatarId || narrationWorking || Boolean(narrationPending)} aria-busy={busy === "narration:avatar"} onClick={() => void generateNarration("avatar")}>{busy === "narration:avatar" ? "正在准备生成视频…" : generationRunning(narration?.avatar_job?.status) ? "正在生成视频…" : "生成视频"}</button></div>
        {narrationJobs.map((value, index) => value && <article className="reference-generation-narration" key={value.id}><GenerationStatus action={index === 0 && narration?.audio_job?.id === value.id ? "生成声音" : "生成视频"} status={value.progress?.phase || (value.status === "submitting" ? "preparing" : value.status)} stage={value.stage} startedAt={value.created_at || value.createdAt} progress={value.progress?.phase === "running" ? value.progress.percent : undefined} error={value.error?.message} active={active} compact /><TaskNumber label="业务编号" value={value.business_number || value.local_record_id} /><TaskNumber label="云端编号" value={value.id} />{generationUncertain(value.status) && (value.request_id || value.requestId) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recoverNarration(value.request_id || value.requestId!)}>查询原口播任务</button>}{value.file_url && value.status === "succeeded" && (value.operation === "tts" ? <AudioPreview controls preload="metadata" src={value.file_url} aria-label="新口播配音" /> : <MediaPreview controls preload="metadata" src={value.file_url} aria-label="新数字人口播" />)}</article>)}
      </>}
      {narrationPending && <div className="reference-generation-feedback"><span>上次口播提交尚未确认。</span><button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recoverNarration()}>查询原口播任务</button></div>}
      {presenterMode !== "none" && job.presenter_job_id && <TaskNumber label="使用的数字人编号" value={job.presenter_job_id} />}
      {!!narration?.history?.length && <details><summary>口播与数字人生成记录</summary><input type="search" aria-label="搜索口播生成记录" placeholder="业务编号、云端编号或原编号" value={narrationSearch} onChange={event => setNarrationSearch(event.target.value)} />{visibleNarrations.map(record => <article className="reference-generation-narration" key={record.id}><strong>{record.stage === "audio" ? "配音" : "数字人视频"} · {generationStateLabel(record.status)}</strong><TaskNumber label="业务编号" value={record.business_number || record.id} /><TaskNumber label="云端编号" value={record.cloud_job_id} />{record.started_at && <p className="footnote">开始：{formatTaskTime(record.started_at)}</p>}{record.finished_at && <p className="footnote">结束：{formatTaskTime(record.finished_at)}</p>}{typeof record.elapsed_seconds === "number" && <p className="footnote">实际耗时：{formatTaskDuration(record.elapsed_seconds)}</p>}{record.error?.message && <p className="alert error">{record.error.message}</p>}{generationUncertain(record.status) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recoverNarration(record.request_id)}>查询原口播任务</button>}</article>)}{!visibleNarrations.length && <p className="muted">没有匹配的生成记录。</p>}</details>}
    </section>
    <section className="reference-generation-stage">
      <div className="reference-generation-heading"><div><span className="reference-generation-step">04</span><h2>合成视频</h2></div></div>
      {eligibleBatches.length > 1 && <label>选择镜头组<select value={chosenBatch?.id || ""} disabled={Boolean(busy) || job.status === "running"} onChange={event => setComposeBatchId(event.target.value)}>{eligibleBatches.map((batch, index) => <option key={batch.id} value={batch.id}>第 {eligibleBatches.length - index} 组 · {batch.shots.filter(shot => shot.status === "succeeded" && shot.file_url).length} 个镜头</option>)}</select></label>}
      {chosenBatch?.shots.some(shot => shot.status !== "succeeded" || !shot.file_url) && <p className="footnote">只使用已完成并保存的镜头，其余镜头不会加入本次视频。</p>}
      {presenterMode !== "none" && !ownPresenterReady && <p className="footnote">{job.presenter_stale || narration?.presenter_stale ? "声音已更新，请重新生成数字人视频，或重新选择已有成片。" : "请先选用或生成与当前口播稿一致的数字人视频。"}</p>}
      {job.composition_run && <TaskNumber label="本次合成编号" value={job.composition_run.id} />}
      <button type="button" className="primary" disabled={Boolean(busy) || scriptDirty || (!chosenBatch && (presenterMode === "none" || !ownPresenterReady)) || working || job.status === "running" || (presenterMode !== "none" && !ownPresenterReady)} onClick={() => void compose()}>{busy === "compose" || job.status === "running" ? "正在合成…" : "合成视频"}</button><p className="footnote">在本机使用 Hypit 合成，不会重复调用生成模型。</p>
    </section>
  </section>;
}
