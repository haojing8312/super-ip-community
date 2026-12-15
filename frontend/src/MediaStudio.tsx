import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import AvatarVideoResult, { localAvatarResult } from "./generation/AvatarVideoResult";
import type { AvatarVideoShot } from "./generation/avatar-video";
import type { ProductionCapability } from "./production-api";
import GenerationAssetDialog from "./generation/GenerationAssetDialog";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, CreationData, CreationListItem, CreationRevision, MediaAsset, MediaConfig, MediaIntent, MediaJob } from "./api";
import MediaLibrary from "./MediaLibrary";
import MediaDialog from "./MediaDialog";
import MediaHandoffs, { createHandoff, type MediaHandoff, type MediaHandoffSnapshot } from "./MediaHandoffs";
import PublishStudio from "./PublishStudio";
import CloudMediaStudio from "./CloudMediaStudio";
import { DraftSaveStatus, useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import "./media.css";
import "./local-draft.css";

const statusNames: Record<MediaJob["status"], string> = { queued: "等待制作", running: "正在制作", succeeded: "制作完成", failed: "制作失败", interrupted: "制作已中断" };
interface MediaStudioProps {
  onWalking?: () => void;
  active: boolean;
  userId: string;
  onAuthError: (error: unknown) => void;
  intent: MediaIntent | null;
  onIntentHandled: () => void;
  onSettings: () => void;
  onPublishingSettings: () => void;
  onPublishVideo?: (job: MediaJob) => void;
  onPublishHistory?: () => void;
  onEditVideo: (job: MediaJob) => void;
  onWriteScript: () => void;
  navigationIntent?: { token: string; avatarId?: string; jobId?: string; cloudJobId?: string; handoffId?: string; batchId?: string; library?: "voice" | "avatar" | "reference_video"; view?: "create" | "cloud-history" | "works" | "handoffs" | "history" } | null;
  onNavigationHandled?: () => void;
}

type ParentJobDraft = Pick<MediaJob, "id" | "script" | "title" | "creation_id" | "revision">;
type MediaDraft = {
  script: string;
  avatarId: string;
  avatarMode?: "single" | "multi";
  shots?: AvatarVideoShot[];
  voiceId: string;
  source: MediaIntent | null;
  parentJob: ParentJobDraft | null;
};

const emptyMediaDraft = (): MediaDraft => ({ script: "", avatarId: "", avatarMode: "single", shots: [], voiceId: "", source: null, parentJob: null });
const isRecord = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null;
const isRevision = (value: unknown): value is number => Number.isSafeInteger(value) && (value as number) > 0;
function isMediaIntent(value: unknown): value is MediaIntent {
  if (!isRecord(value) || typeof value.token !== "string" || typeof value.script !== "string" || typeof value.title !== "string") return false;
  const linked = typeof value.creation_id === "string" && !!value.creation_id.trim() && isRevision(value.revision);
  const unlinked = value.creation_id === undefined && value.revision === undefined;
  return linked || unlinked;
}
function isParentJobDraft(value: unknown): value is ParentJobDraft {
  if (!isRecord(value) || typeof value.id !== "string" || !value.id.trim() || typeof value.script !== "string"
      || (value.title !== undefined && typeof value.title !== "string")) return false;
  const linked = typeof value.creation_id === "string" && !!value.creation_id.trim() && isRevision(value.revision);
  const unlinked = value.creation_id == null && value.revision == null;
  return linked || unlinked;
}
function isMediaDraft(value: unknown): value is MediaDraft {
  return isRecord(value) && typeof value.script === "string" && typeof value.avatarId === "string" && typeof value.voiceId === "string"
    && (value.avatarMode === undefined || value.avatarMode === "single" || value.avatarMode === "multi")
    && (value.shots === undefined || Array.isArray(value.shots) && value.shots.length <= 32 && value.shots.every(shot => isRecord(shot) && typeof shot.avatar_id === "string" && (shot.duration === undefined || typeof shot.duration === "number" && Number.isFinite(shot.duration))))
    && (value.source === null || isMediaIntent(value.source)) && (value.parentJob === null || isParentJobDraft(value.parentJob));
}
function DraftControls({ status, onDiscard, onReload }: { status: DraftSaveStatus; onDiscard: () => Promise<void>; onReload: () => Promise<void> }) {
  const failed = status.state === "error" || status.state === "conflict";
  return <div className={`local-draft-state is-${failed ? "error" : status.state}`} role={failed ? "alert" : "status"}>
    <span>{status.message}</span><span>{status.state === "conflict" && <button type="button" className="text-button" onClick={() => void onReload()}>重新读取另一窗口草稿</button>}<button type="button" className="text-button" onClick={() => void onDiscard()}>丢弃草稿</button></span>
  </div>;
}

export default function MediaStudio(props: MediaStudioProps) {
  return <MediaStudioForUser key={props.userId} {...props} />;
}

function MediaStudioForUser({ active, userId, onAuthError, intent, onIntentHandled, onSettings, onPublishingSettings, onPublishVideo, onPublishHistory, onEditVideo, onWriteScript, navigationIntent, onNavigationHandled, onWalking }: MediaStudioProps) {
  const confirm = useConfirmDialog(active);
  const creationTab = "cloud" as const;
  const draft = useLocalDraft({ userId, kind: "media-studio", initialValue: emptyMediaDraft, validate: isMediaDraft });
  const latestDraft = useRef(draft.value);
  latestDraft.current = draft.value;
  const intentHandled = useRef(onIntentHandled);
  intentHandled.current = onIntentHandled;
  const [assets, setAssets] = useState<MediaAsset[]>([]);
  const [assetsLoaded, setAssetsLoaded] = useState(false);
  const [assetError, setAssetError] = useScopedError();
  const [config, setConfig] = useState<MediaConfig | null>(null);
  const [localAvatarCapability, setLocalAvatarCapability] = useState<ProductionCapability | null>(null);
  const [jobs, setJobs] = useState<MediaJob[]>([]);
  const [jobsLoaded, setJobsLoaded] = useState(false);
  const [jobsError, setJobsError] = useScopedError();
  const [tab, setTab] = useState<"cloud-history" | "cloud" | "create" | "works" | "handoffs" | "publish" | "history">("cloud");
  useEffect(() => {
    if (active && (tab === "cloud" || tab === "create") && tab !== creationTab) setTab(creationTab);
  }, [active, creationTab, tab]);
  const [selectedJob, setSelectedJob] = useState("");
  const requestedJob = useRef("");
  const [publishingJob, setPublishingJob] = useState("");
  const [publishingBatch, setPublishingBatch] = useState("");
  const { avatarId: avatar, voiceId: voice, script, source, parentJob } = draft.value;
  const updateDraftField = useCallback(<K extends keyof MediaDraft,>(field: K, value: MediaDraft[K]) => {
    draft.update(previous => ({ ...previous, [field]: value }));
  }, [draft.update]);
  const setAvatar = useCallback((value: string) => updateDraftField("avatarId", value), [updateDraftField]);
  const setVoice = useCallback((value: string) => updateDraftField("voiceId", value), [updateDraftField]);
  const setScript = useCallback((value: string) => updateDraftField("script", value), [updateDraftField]);
  const setSource = useCallback((value: MediaIntent | null) => updateDraftField("source", value), [updateDraftField]);
  const setParentJob = useCallback((value: ParentJobDraft | null) => updateDraftField("parentJob", value), [updateDraftField]);
  const [handoff, setHandoff] = useState(false);
  const [copied, setCopied] = useState(false);
  const [handoffError, setHandoffError] = useScopedError();
  const [preparingHandoff, setPreparingHandoff] = useState(false);
  const [preparedHandoff, setPreparedHandoff] = useState<MediaHandoff | null>(null);
  const [handoffRefresh, setHandoffRefresh] = useState(0);
  const handoffRequest = useRef<{ fingerprint: string; id: string } | null>(null);
  const handoffInFlight = useRef(false);
  const [library, setLibrary] = useState<Exclude<MediaAsset["kind"], "reference_audio"> | null>(null);
  const [cloudJobId, setCloudJobId] = useState("");
  const [handoffId, setHandoffId] = useState("");
  const navigationSeen = useRef("");
  useEffect(() => {
    if (!active || !navigationIntent || navigationSeen.current === navigationIntent.token) return;
    navigationSeen.current = navigationIntent.token;
    if (navigationIntent.view) setTab(navigationIntent.view);
    if (navigationIntent.library) setLibrary(navigationIntent.library);
    if (navigationIntent.avatarId) setAvatar(navigationIntent.avatarId);
    if (navigationIntent.handoffId) setHandoffId(navigationIntent.handoffId);
    if (navigationIntent.cloudJobId) setCloudJobId(navigationIntent.cloudJobId);
    if (navigationIntent.jobId) {
      const id = navigationIntent.jobId;
      const token = navigationIntent.token;
      requestedJob.current = id;
      setSelectedJob(id);
      void api<{ job: MediaJob }>(`/media/jobs/${encodeURIComponent(id)}`).then(({ job }) => {
        if (alive.current && navigationSeen.current === token) setJobs(previous => [job, ...previous.filter(item => item.id !== id)]);
      }).catch(reason => { if (alive.current && navigationSeen.current === token) fail(reason); });
    }
    if (navigationIntent.batchId) setPublishingBatch(navigationIntent.batchId);
    onNavigationHandled?.();
  }, [active, navigationIntent?.token, onNavigationHandled]);
  const [scriptPicker, setScriptPicker] = useState(false);
  const [scripts, setScripts] = useState<CreationListItem[]>([]);
  const [scriptLoading, setScriptLoading] = useState(false);
  const [scriptError, setScriptError] = useScopedError();
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [assetDialog, setAssetDialog] = useState<"voice" | "avatar" | "avatar_image" | null>(null);
  const alive = useRef(false);
  const seen = useRef("");
  const submitting = useRef(false);
  const scriptSequence = useRef(0);
  const scriptConfirmation = useRef<AbortController | null>(null);
  const request = useRef<{ payload: string; id: string } | null>(null);
  const fail = useCallback((e: unknown) => {
    if (!alive.current) return;
    if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e);
    else setError(e instanceof Error ? e : "操作失败，请重试。");
  }, [onAuthError]);
  const load = useCallback(async () => {
    const results = await Promise.allSettled([api<{items:MediaAsset[]}>("/media/assets"), api<{config:MediaConfig; capabilities?: { avatar?: ProductionCapability }}>("/media/config"), api<{items:MediaJob[]}>("/media/jobs")]);
    if (!alive.current) return;
    const [a, c, j] = results;
    if (a.status === "fulfilled") { setAssets(a.value.items); setAssetsLoaded(true); setAssetError(""); }
    else { setAssetError(a.reason instanceof Error ? a.reason : "素材读取失败，请重试。"); fail(a.reason); }
    if (c.status === "fulfilled") {
      setConfig(c.value.config);
      setLocalAvatarCapability(c.value.capabilities?.avatar || null);
      draft.hydrate(previous => {
        const avatarId = previous.avatarId || c.value.config.default_avatar_id;
        const voiceId = previous.voiceId || c.value.config.default_voice_id;
        return avatarId === previous.avatarId && voiceId === previous.voiceId ? previous : { ...previous, avatarId, voiceId };
      });
    } else fail(c.reason);
    if (j.status === "fulfilled") { setJobs(previous => { const extra = previous.find(item => item.id === requestedJob.current && !j.value.items.some(row => row.id === item.id)); return extra ? [extra, ...j.value.items] : j.value.items; }); setJobsLoaded(true); setJobsError(""); }
    else { setJobsError(j.reason instanceof Error ? j.reason : "作品读取失败，请重试。"); fail(j.reason); }
    setLoaded(results.every(r => r.status === "fulfilled"));
  }, [fail]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!active || intent) { setScriptPicker(false); setScriptLoading(false); }
    return () => { scriptSequence.current++; scriptConfirmation.current?.abort(); };
  }, [active, intent?.token]);
  useEffect(() => { if (active) void load(); }, [active, load]);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const timer = setInterval(() => { void api<{items:MediaJob[]}>("/media/jobs").then(async r => { if (requestedJob.current && !r.items.some(item => item.id === requestedJob.current)) { const extra = await api<{job:MediaJob}>(`/media/jobs/${encodeURIComponent(requestedJob.current)}`); r.items = [extra.job, ...r.items]; } if (!cancelled) { setJobs(r.items); setJobsLoaded(true); setJobsError(""); } }).catch(e => { if (!cancelled) fail(e); }); }, 3000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [active, fail]);
  useEffect(() => {
    if (!active || !intent || intent.token === seen.current) return;
    const incomingIntent = intent;
    const controller = new AbortController();
    const snapshot = draft.value;
    const currentLink = snapshot.source?.creation_id && snapshot.source.revision !== undefined ? `${snapshot.source.creation_id}:${snapshot.source.revision}` : "";
    const incomingLink = intent.creation_id && intent.revision !== undefined ? `${intent.creation_id}:${intent.revision}` : "";
    const replacesAssociation = !!snapshot.parentJob || (!!currentLink && currentLink !== incomingLink);
    async function applyIntent() {
      const accepted = !(replacesAssociation || (snapshot.script.trim() && snapshot.script !== incomingIntent.script)) || await confirm({
        title: "替换当前口播稿？", message: `将载入《${incomingIntent.title}》，当前输入会被选中的口播稿替换。`,
        details: replacesAssociation ? ["当前来源或原作品关联也会替换；即使文案相同，后续任务仍会使用新的来源。"] : undefined,
        note: "当前修改不会保留，已保存的文稿与作品不受影响。",
        confirmLabel: "替换口播稿", cancelLabel: "继续编辑", tone: "danger", signal: controller.signal,
      });
      if (controller.signal.aborted || !alive.current || latestDraft.current !== snapshot) return;
      seen.current = incomingIntent.token;
      if (accepted) {
        draft.update({ ...snapshot, script: incomingIntent.script, source: incomingIntent, parentJob: null });
        setTab("cloud"); setNotice(`已载入口播稿《${incomingIntent.title}》。`);
      }
      intentHandled.current();
    }
    void applyIntent();
    return () => controller.abort();
  }, [active, intent?.token, intent?.script, intent?.title, intent?.creation_id, intent?.revision, confirm, draft.value, draft.update]);

  async function openScripts() {
    scriptConfirmation.current?.abort();
    const sequence = ++scriptSequence.current;
    setScriptPicker(true); setScriptLoading(true); setScriptError("");
    try {
      const result = await api<{items:CreationListItem[]}>("/creations");
      if (alive.current && sequence === scriptSequence.current) setScripts(result.items.filter(item => item.format === "script"));
    } catch (e) { if (sequence === scriptSequence.current) { setScriptError(e instanceof Error ? e : "文稿加载失败。"); if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e); } }
    finally { if (alive.current && sequence === scriptSequence.current) setScriptLoading(false); }
  }
  function closeScripts() { scriptSequence.current++; scriptConfirmation.current?.abort(); setScriptPicker(false); setScriptLoading(false); }
  async function selectScript(item: CreationListItem) {
    scriptConfirmation.current?.abort();
    const controller = new AbortController();
    scriptConfirmation.current = controller;
    const sequence = ++scriptSequence.current;
    setScriptLoading(true); setScriptError("");
    try {
      const { creation } = await api<{creation:CreationData}>(`/creations/${encodeURIComponent(item.id)}`);
      if (!alive.current || controller.signal.aborted || sequence !== scriptSequence.current) return;
      if (creation.format !== "script" || creation.approved_revision === null) throw new Error("这篇文稿还没有已确认版本，请先在开始创作中确认口播稿。");
      const { revision } = await api<{revision:CreationRevision}>(`/creations/${encodeURIComponent(item.id)}/revisions/${creation.approved_revision}`);
      if (!alive.current || controller.signal.aborted || sequence !== scriptSequence.current) return;
      const snapshot = latestDraft.current;
      const currentLink = snapshot.source?.creation_id && snapshot.source.revision !== undefined ? `${snapshot.source.creation_id}:${snapshot.source.revision}` : "";
      const incomingLink = `${creation.id}:${revision.number}`;
      const replacesAssociation = !!snapshot.parentJob || (!!currentLink && currentLink !== incomingLink);
      if ((replacesAssociation || (snapshot.script.trim() && snapshot.script !== revision.body)) && !await confirm({
        title: "替换当前口播稿？", message: `将载入《${revision.title}》的已确认版本 ${revision.number}，当前输入会被替换。`,
        details: replacesAssociation ? ["当前来源或原作品关联也会替换；即使文案相同，后续任务仍会使用新的来源。"] : undefined,
        note: "当前修改不会保留，已保存的文稿与作品不受影响。",
        confirmLabel: "替换口播稿", cancelLabel: "继续编辑", tone: "danger", signal: controller.signal,
      })) return;
      if (!alive.current || controller.signal.aborted || sequence !== scriptSequence.current || latestDraft.current !== snapshot) return;
      draft.update({ ...snapshot, parentJob: null, script: revision.body, source: { token: crypto.randomUUID(), creation_id: creation.id, revision: revision.number, title: revision.title, script: revision.body } });
      setNotice(`已载入《${revision.title}》的已确认版本 ${revision.number}。`); closeScripts();
    } catch (e) { if (alive.current && sequence === scriptSequence.current) { setScriptError(e instanceof Error ? e : "文稿加载失败。"); if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e); } }
    finally { if (alive.current && sequence === scriptSequence.current) setScriptLoading(false); }
  }
  function openHandoff() { setCopied(false); setHandoffError(""); setHandoff(true); }
  async function revise(previous: MediaJob) {
    const snapshot = draft.value;
    if (script.trim() && script !== previous.script && !await confirm({
      title: "载入原作品文稿？", message: "当前视频草稿的文案、素材选择与来源关联会被这件作品的输入替换。",
      note: "当前修改不会保留；重新制作会保存为新版本，原作品保留。",
      confirmLabel: "载入原稿", cancelLabel: "继续编辑", tone: "danger",
    })) return;
    if (latestDraft.current !== snapshot) return;
    setParentJob({ id: previous.id, script: previous.script, title: previous.title, creation_id: previous.creation_id, revision: previous.revision }); setSource(previous.creation_id && previous.revision != null && previous.script ? { token: crypto.randomUUID(), creation_id: previous.creation_id, revision: previous.revision, script: previous.script, title: previous.title || "原作品口播稿" } : null); setScript(previous.script || "");
    setAvatar(previous.avatar && assets.some(a => a.id === previous.avatar?.id) ? previous.avatar.id : "");
    setVoice(previous.voice && assets.some(a => a.id === previous.voice?.id) ? previous.voice.id : "");
    draft.update(value => ({ ...value, avatarMode: previous.shots && previous.shots.length > 1 ? "multi" : "single", shots: (previous.shots || []).map(shot => ({ avatar_id: shot.avatar_id })) }));
    setTab("create");
    setNotice(previous.script ? "已载入原稿。修改后制作会保存为新版本，原作品保留。" : "原作品没有保存口播稿。请让 WorkBuddy 查找原工程；找不到时，请提供原稿或工程位置。");
    if (!previous.script) openHandoff();
  }
  async function copyHandoff() {
    if (handoffInFlight.current) return;
    if (draft.value.avatarMode === "multi" && (!draft.value.shots?.length || draft.value.shots.some(shot => !assets.some(asset => asset.id === shot.avatar_id && asset.kind === "avatar")))) {
      setHandoffError("请先为每个镜头选择形象，再交给 WorkBuddy 制作。"); return;
    }
    handoffInFlight.current = true;
    setPreparingHandoff(true); setHandoffError(""); setCopied(false);
    const metadata = { avatar_id: currentAvatar?.id, ...(draft.value.avatarMode === "multi" ? { shots: (draft.value.shots || []).map(shot => ({ avatar_id: shot.avatar_id, expected_version: assets.find(asset => asset.id === shot.avatar_id)?.version })) } : {}), voice_id: currentVoice?.id, ...(source?.creation_id && source.script === script ? { creation_id: source.creation_id, revision: source.revision } : {}), parent_job_id: parentJob?.id };
    const payload = { title: (source?.title || parentJob?.title || script.trim().slice(0, 50) || "新的数字人视频").slice(0, 200), instruction: handoffInstruction, script, ...metadata };
    const fingerprint = JSON.stringify(payload);
    if (handoffRequest.current?.fingerprint !== fingerprint) handoffRequest.current = { fingerprint, id: crypto.randomUUID() };
    let prepared: MediaHandoff;
    try {
      prepared = await createHandoff({ request_id: handoffRequest.current.id, ...payload });
      if (!alive.current) return;
      setPreparedHandoff(prepared); setHandoffRefresh(value => value + 1);
    } catch (error) {
      if (error instanceof ApiError && isAuthenticationError(error)) onAuthError(error);
      else if (alive.current) setHandoffError(error instanceof Error ? error : "交接任务未保存，请重试。");
      handoffInFlight.current = false; setPreparingHandoff(false);
      return;
    }
    const text = `${prepared.snapshot.instruction}\n\n交接单 ID：${prepared.id}\n请先调用 media_handoff_get 读取固定输入，再调用 media_handoff_update 回写 accepted/running/needs_input/failed 的真实状态。完成后调用 media_result_import，传入 handoff_id=${prepared.id}，归档真实成片。`;
    try { await navigator.clipboard.writeText(text); if (alive.current) setCopied(true); }
    catch { if (alive.current) setHandoffError("交接任务已保存，但未能复制。可重试复制，或到「WorkBuddy任务」读取指令。不会重复创建。"); }
    finally { handoffInFlight.current = false; if (alive.current) setPreparingHandoff(false); }
  }
  const currentAvatar = assets.find(a => a.id === (draft.value.avatarMode === "multi" ? draft.value.shots?.[0]?.avatar_id : avatar) && a.kind === "avatar");
  const currentVoice = assets.find(a => a.id === voice && a.kind === "voice");
  const handoffInstruction = `语音只使用工作台云端服务或已有音频，不安装或执行本机语音模型，按业务要求确认费用。请用 easegen-video-talkcraft Skill 的兼容画面与渲染步骤${parentJob ? "修改原作品并制作新版本" : "制作数字人视频"}。通过 super-ip-workbench 连接器调用 media_context_get${source?.creation_id && source.script === script ? "（传入关联资料中的 creation_id 与 revision）" : ""}读取形象、声音${source?.creation_id && source.script === script ? "和已确认稿" : ""}${parentJob ? "，用 media_jobs_list 找到关联原作品" : ""}；${!script ? parentJob ? "先从已有上下文查找原工程，找不到时请我提供原稿或工程位置，不要猜测原稿；" : "先和我确认口播稿，再制作；" : ""}完成后调用 media_result_import 将真实成片保存到工作台${parentJob ? "并关联原作品，保留旧版本" : ""}。` + (draft.value.avatarMode === "multi" ? `\n本次按顺序使用 ${(draft.value.shots || []).length} 个镜头，请读取交接资料中的 shots，沿用每个形象的固定版本，生成完整配音后平均分配镜头时长。` : "");
  const job = jobs.find(j => j.id === selectedJob) ?? (selectedJob ? undefined : jobs[0]);
  const running = jobs.some(j => ["running", "queued"].includes(j.status));
  const characters = Array.from(script.replace(/\s/g, "")).length;
  const seconds = Math.max(1, Math.ceil(characters / 4));
  const configured = Boolean(config && (["skill_root", "python_executable", "tts_root", "tts_python", "tts_model_dir", "dh_engine_root", "alignment_model"] as const).every(key => config[key]?.trim()));
  async function discardDraft() {
    const snapshot = draft.value;
    if ((script || avatar || voice || source || parentJob) && !await confirm({
      title: "丢弃当前视频草稿？", message: "当前草稿的文案、素材选择和来源关联会从本机清除，已生成的作品和素材会保留。",
      confirmLabel: "放弃修改", cancelLabel: "继续编辑", tone: "danger",
    })) return;
    if (latestDraft.current !== snapshot) return;
    draft.discard(undefined, snapshot);
    setNotice("");
  }
  async function reloadDraft() {
    const snapshot = draft.value;
    if (!await confirm({
      title: "替换当前窗口草稿？", message: "将读取另一窗口保存的视频草稿，当前窗口尚未保存的输入会丢失。",
      confirmLabel: "放弃修改并读取", cancelLabel: "继续编辑", tone: "danger",
    }) || latestDraft.current !== snapshot) return;
    draft.reload();
    setNotice("");
  }
  async function retryHandoff(snapshot: MediaHandoffSnapshot) {
    const currentDraft = draft.value;
    if ((script.trim() || source || parentJob) && !await confirm({
      title: "载入交接任务输入？", message: "当前视频草稿将被这份交接任务保存的文案、素材选择和来源关联替换。",
      note: "原交接记录会保留，继续制作时会准备新的任务。",
      confirmLabel: "替换并载入", cancelLabel: "继续编辑", tone: "danger",
    })) return;
    if (latestDraft.current !== currentDraft) return;
    draft.update({
      script: snapshot.script, avatarId: snapshot.avatar_id || "", voiceId: snapshot.voice_id || "",
      source: snapshot.creation_id && snapshot.revision ? { token: crypto.randomUUID(), creation_id: snapshot.creation_id, revision: snapshot.revision, title: snapshot.title, script: snapshot.script } : null,
      parentJob: snapshot.parent_job_id ? { id: snapshot.parent_job_id, script: snapshot.parent_job?.script || "", title: snapshot.parent_job?.title } : null,
    });
    draft.update(value => ({ ...value, avatarMode: snapshot.shots && snapshot.shots.length > 1 ? "multi" : "single", shots: (snapshot.shots || []).map(shot => ({ avatar_id: shot.avatar_id })) }));
    handoffRequest.current = null; setPreparedHandoff(null); setTab("create"); openHandoff();
  }
  return <div className="media-studio">
    <header className="media-heading"><div><h1>数字人视频</h1><p>使用云端声音与数字人服务制作视频，历史作品和 WorkBuddy 制作记录继续保留。</p></div><div className="media-header-actions">{onWalking && <button className="secondary" type="button" onClick={onWalking}>走路口播</button>}<button className="text-button" onClick={() => setLibrary("avatar")}>管理形象与声音</button><button className="text-button" onClick={onSettings}>制作设置</button></div></header>
    <div className="media-navigation"><div className="media-tabs" aria-label="视频工作区">{tab === "cloud-history" && <button className="is-active" aria-pressed="true">云端生成记录</button>}<button className={tab === "cloud" || tab === "create" ? "is-active" : ""} aria-pressed={tab === "cloud" || tab === "create"} onClick={() => setTab(creationTab)}>制作视频</button><button className={tab === "works" || tab === "publish" ? "is-active" : ""} aria-pressed={tab === "works" || tab === "publish"} onClick={() => setTab("works")}>我的作品{jobs.length > 0 && <span>{jobs.length}</span>}</button><button className={tab === "history" ? "is-active" : ""} aria-pressed={tab === "history"} onClick={() => onPublishHistory ? onPublishHistory() : setTab("history")}>发布记录</button><button className={tab === "handoffs" ? "is-active" : ""} aria-pressed={tab === "handoffs"} onClick={() => setTab("handoffs")}>WorkBuddy任务</button></div>{configured ? <button className="text-button media-config-state" onClick={onSettings}>检查制作环境</button> : <button className="text-button media-config-state" onClick={onSettings}>完成制作设置</button>}</div>
    {(tab === "cloud" || tab === "create") && <DraftControls status={draft.status} onDiscard={discardDraft} onReload={reloadDraft} />}
    {error && <div className="alert error media-feedback" role="alert">{error}<button className="text-button" onClick={() => { setError(""); void load(); }}>刷新</button></div>}
    {notice && <div className="media-feedback media-notice" role="status"><span>{notice}</span><button className="text-button" aria-label="关闭提示" onClick={() => setNotice("")}>×</button></div>}
    {tab === "cloud-history" ? <CloudMediaStudio userId={userId} historyOnly initialJobId={cloudJobId} active={active} onAuthError={onAuthError} onArchived={() => void load()} /> : (tab === "cloud" || tab === "create") ? <CloudMediaStudio userId={userId} sourceKey={source?.creation_id ? `creation:${source.creation_id}:${source.revision}` : parentJob ? `video:${parentJob.id}` : source ? `reference:${source.token}` : "standalone"} initialJobId={cloudJobId} active={active} onAuthError={onAuthError} text={script} onTextChange={setScript} selectedVoiceId={voice} selectedAvatarId={avatar} onVoiceChange={setVoice} onAvatarChange={setAvatar} onArchived={() => void load()} /> : tab === "handoffs" ? <MediaHandoffs initialId={handoffId} embedded onRetry={retryHandoff} active={active && tab === "handoffs"} onAuthError={onAuthError} refreshKey={handoffRefresh} onPrepare={() => { handoffRequest.current = null; setPreparedHandoff(null); setTab("create"); openHandoff(); }} onOpenResult={id => { setSelectedJob(id); setTab("works"); void load(); }} /> : tab === "publish" ? <PublishStudio active={active} userId={userId} mode="prepare" job={jobs.find(item => item.id === publishingJob)} onBack={() => setTab("works")} onSubmitted={id => { setPublishingBatch(id); setTab("history"); }} onAuthError={onAuthError} onSettings={onPublishingSettings} /> : tab === "history" ? <PublishStudio active={active} userId={userId} mode="history" initialBatchId={publishingBatch} onBack={() => setTab("works")} onSubmitted={() => undefined} onAuthError={onAuthError} onSettings={onPublishingSettings} /> : <section className="panel media-works" aria-labelledby="media-works-heading"><div className="media-section-heading"><h2 id="media-works-heading">我的作品</h2><button className="text-button" onClick={() => void load()}>刷新</button></div>{!jobsLoaded && !jobsError ? <p className="media-list-state" role="status">正在读取作品…</p> : !jobsLoaded && jobsError ? <div className="media-list-state"><p>作品暂时无法读取，已制作的内容不会因此删除。</p><button className="secondary" onClick={() => void load()}>重新读取作品</button></div> : !jobs.length ? <div className="media-empty-works"><h3>你的第一支视频，从一句话开始</h3><button className="primary" onClick={() => setTab("create")}>创建视频</button></div> : <div className="media-works-layout"><div className="media-jobs" aria-label="制作任务">{jobs.map(j => <button key={j.id} className={`secondary ${j.id === job?.id ? "media-selected" : ""}`} aria-pressed={j.id === job?.id} onClick={() => setSelectedJob(j.id)}><strong className="media-work-title">{j.title || j.script.slice(0, 60) || "未命名视频"}</strong><span className={`media-work-status media-work-status-${j.status}`}>{statusNames[j.status]}</span><small>{new Date(j.created_at).toLocaleString("zh-CN", { hour12: false })}{j.parent_job_id ? " · 新版本" : ""}</small></button>)}</div>{job && <div className="media-job-detail"><h3>{job.title || job.script.slice(0, 60) || "未命名视频"}</h3><AvatarVideoResult value={localAvatarResult(job)} active={active} />{job.error && <><p className="alert error" role="alert">{job.error.message}</p>{job.origin !== "workbuddy_skill" && <button className="text-button" onClick={onSettings}>检查制作设置</button>}</>}{job.status === "succeeded" && <><button type="button" className="primary" onClick={() => { if (onPublishVideo) onPublishVideo(job); else { setPublishingJob(job.id); setTab("publish"); } }}>发布视频</button><button className="secondary" onClick={() => onEditVideo(job)}>继续 AI 剪辑</button></>}{["succeeded", "failed", "interrupted"].includes(job.status) && <div className="ip-actions"><button className="secondary" onClick={() => revise(job)}>{job.status === "succeeded" ? "修改后制作新版本" : "载入原稿，重新制作"}</button></div>}{job.status === "interrupted" && <p className="media-help">原任务已中断。重新制作会创建新任务并保留这条记录，不是从中断位置续制。</p>}<p className="media-help">{job.origin === "workbuddy_skill" ? "WorkBuddy 制作" : "工作台 · 快速口播"}{job.parent_job_id ? " · 基于已有作品的新版本" : ""}</p><details><summary>本次口播稿</summary><p className="media-job-script">{job.script || "这件作品未保存口播稿。请在 WorkBuddy 中找到原工程继续修改。"}</p></details></div>}</div>}</section>}
    {handoff && <MediaDialog title="在 WorkBuddy 中制作" onClose={() => setHandoff(false)}><div className="media-handoff"><p>将口播稿和所选素材交给 WorkBuddy，继续制作分镜、配画面与成片。</p><div className="media-handoff-summary"><strong>{parentJob ? `修改作品：${parentJob.title || parentJob.script.slice(0, 30) || "未命名视频"}` : source?.title || "当前口播稿"}</strong><p>形象：{currentAvatar?.name || (parentJob ? "请 WorkBuddy 确认原形象" : "在 WorkBuddy 中选择")} · 声音：{currentVoice?.name || (parentJob ? "请 WorkBuddy 确认原声音" : "在 WorkBuddy 中选择")}</p><p>{script ? `${characters} 字 · ${script.slice(0, 100)}${script.length > 100 ? "…" : ""}` : parentJob ? "请 WorkBuddy 查找原工程，找不到时向我索取，不猜测原稿。" : "先在 WorkBuddy 中确认口播稿，再开始制作。"}</p></div><details className="media-handoff-details"><summary>查看发送给 WorkBuddy 的内容</summary><p className="media-handoff-instruction">{handoffInstruction}</p></details><p className="media-help">指令包含所选素材和口播稿。WorkBuddy 完成后会通过连接器将成片保存到「我的作品」，旧版本会保留。</p>{handoffError && <p role="alert" className="alert error">{handoffError}</p>}<button className="primary" disabled={preparingHandoff} onClick={() => void copyHandoff()}>{preparingHandoff ? "正在保存交接任务…" : copied ? "已复制，去 WorkBuddy 粘贴" : "保存交接并复制指令"}</button>{preparedHandoff && <p className="media-help">交接任务已保存。复制指令不代表已经开始制作。<button className="text-button" onClick={() => { setHandoff(false); setTab("handoffs"); }}>查看WorkBuddy任务</button></p>}</div></MediaDialog>}
    {active && assetDialog && <GenerationAssetDialog kind={assetDialog} onClose={() => setAssetDialog(null)} onAuthError={onAuthError} onImported={async asset => { await load(); if (asset.kind === "voice") setVoice(asset.id); else setAvatar(asset.id); }} />}
    {library && <MediaLibrary active={active} loading={!assetsLoaded && !assetError} loadError={assetError} kind={library} assets={assets} config={config} selectedId={library === "voice" ? voice : avatar} onSelect={asset => { if (asset.kind === "avatar") setAvatar(asset.id); if (asset.kind === "voice") setVoice(asset.id); setLibrary(null); }} onChanged={load} onClose={() => setLibrary(null)} onAuthError={onAuthError} />}
    {scriptPicker && <MediaDialog title="选择已有口播稿" onClose={closeScripts}><div className="media-script-picker"><p className="media-help">选择后将读取这篇口播稿的已确认版本。</p>{scriptError && <div className="alert error" role="alert"><p>{scriptError}</p><button className="secondary" onClick={() => void openScripts()}>重新读取口播稿</button></div>}{scriptLoading ? <p role="status">正在读取口播稿…</p> : !scripts.length && scriptError ? null : !scripts.length ? <div><p>还没有口播稿。可以先完成并确认文稿，也可以直接输入。</p><button className="primary" onClick={() => { closeScripts(); onWriteScript(); }}>去创作口播稿</button></div> : <div className="media-script-list">{scripts.map(item => <button key={item.id} className="secondary" onClick={() => void selectScript(item)}><strong>{item.title || "未命名口播稿"}</strong><span>{item.status === "approved" ? "已确认" : "读取已确认版本"} · {new Date(item.updated_at).toLocaleDateString()}</span></button>)}</div>}</div></MediaDialog>}
  </div>;
}
