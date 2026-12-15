import { importVideoSource, mediaExtensions, mediaFileIssue } from "./video-source-import";
import { isAuthenticationError } from "./feedback-policy";
import { useTaskSpeechFees } from './task-speech-fees';
import { useScopedError, useFeedbackNotice } from "./Notifications";
import MediaPreview, { AudioPreview } from "./MediaPreview";
import { useCallback, useEffect, useRef, useState } from "react";
import AsrSetup from "./AsrSetup";
import {
  api, ApiError, type CreationData, type CreationRevision, type IpProfileData,
  type MediaIntent, type VideoCopyProject,
  type VideoCopyProjectDetail, type VideoCopyProjectSummary, type VideoDownloadJob,
  type VideoSourceText, type VideoTranscriptionJob, type VideoAsrStatus,
} from "./api";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import PromptTemplateManager from "./PromptTemplateManager";
import CopyReviewDialog from "./CopyReviewDialog";
import RewriteAction from "./RewriteAction";
import { rewriteSectionProgress } from "./rewrite-length";
import RewriteProgress from "./RewriteProgress";
import RewriteModeControl, { readRewritePreference, saveRewritePreference, useRewriteProfile, type RewriteMode, type RewriteProfileState } from "./RewriteModeControl";
import ScriptEditor, { ScriptCandidate } from "./generation/ScriptEditor";
import useRewriteCandidate from "./generation/useRewriteCandidate";
import { streamRewrite, type RewriteUpdate } from "./rewrite-stream";
import { countCopyWords, writingApi, type PromptTemplate } from "./writing-api";
import type { CopyWorkflowBridge } from "./reference-clone/workflow-bridge";
import "./video-copy-studio.css";
import "./reference-copy.css";
import { TopicWorkflowStatus } from './TopicLibrary';

export type VideoCopyIntent = { token: string; project_id: string; step: "extract" | "rewrite"; run_id?: string; child_id?: string; navigation_only?: boolean };
type Props = {
  active: boolean;
  userId: string;
  onAuthError: (error: unknown) => void;
  onCreateVideo: (intent: Omit<MediaIntent, "token">) => void;
  onOpenMediaSettings: () => void;
  onWorkDirectory?: () => void;
  onOpenProfile?: () => void;
  intent?: VideoCopyIntent | null;
  onIntentHandled?: (token: string) => void;
  onBackToLearning?: () => void;
  onStepChange?: (step: "extract" | "rewrite") => void;
  viewStep?: "extract" | "rewrite";
  embedded?: boolean;
  referenceLayout?: boolean;
  onProjectCreated?: (id:string) => void;
  onWorkflowChange?: (bridge: CopyWorkflowBridge) => void;
};
const noWorkflowAction = () => {};
const noNewTask = () => false;
const uploadIcon = new URL("./reference-clone/icons/cloud-arrow-down.svg", import.meta.url).href;

function PlatformShortcuts() {
  return <nav className="vc-reference-shortcuts" aria-label="打开视频平台"><span>快捷打开</span><a href="https://www.douyin.com/" target="_blank" rel="noreferrer">抖音</a><a href="https://www.kuaishou.com/" target="_blank" rel="noreferrer">快手</a><a href="https://www.xiaohongshu.com/" target="_blank" rel="noreferrer">小红书</a></nav>;
}
type WorkDraft = {
  sourceInput: string;
  product: string;
  sellingPoints: string;
  audience: string;
  style: string;
  targetSeconds: string;
  targetWords?: string;
  targetWordsCustom?: boolean;
  promptTemplateId?: string;
  promptTemplateVersion?: number | null;
  copyReviewId?: string;
  manualText: string;
  manualRequestId: string;
  editorTitle: string;
  editorBody: string;
  editorCreationId?: string;
  editorBaseRevision: number | null;
  editorDirty: boolean;
  downloadJobId: string;
  downloadRequestId: string;
  transcriptionJobId: string;
  transcriptionRequestId: string;
  rewriteRequestId: string;
  rewriteMode?: RewriteMode;
  rewriteModelPolicy?: "fast" | "configured";
  rewriteProfileVersion?: number;
  scriptSaveRequest?: { id: string; payload: string };
  workspaceStep?: "extract" | "rewrite";
  extractionIntent?: "download" | "transcribe" | "paused" | "complete";
  extractionSourceId?: string;
  extractionBaseSourceId?: string | null;
  extractionBaseTextId?: string | null;
  transcriptionSourceId?: string;
  manualSourceId?: string;
  manualBaseTextId?: string;
  manualDirty?: boolean;
  viewedSourceId?: string;
  viewedTextId?: string;
  sourceMode?: "link" | "local";
  importRequestId?: string;
  importFileKey?: string;
  importFileName?: string;
};
function isWorkDraft(value: unknown): value is WorkDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as Partial<WorkDraft>;
  return ["sourceInput", "product", "sellingPoints", "audience", "style", "targetSeconds",
    "manualText", "manualRequestId", "editorTitle", "editorBody", "downloadJobId", "downloadRequestId",
    "transcriptionJobId", "transcriptionRequestId", "rewriteRequestId"].every(key =>
    typeof draft[key as keyof WorkDraft] === "string") &&
    (draft.editorCreationId === undefined || typeof draft.editorCreationId === "string") &&
    ["targetWords", "promptTemplateId", "copyReviewId"].every(key => draft[key as keyof WorkDraft] === undefined || typeof draft[key as keyof WorkDraft] === "string") &&
    (draft.targetWordsCustom === undefined || typeof draft.targetWordsCustom === "boolean") &&
    (draft.rewriteMode === undefined || ["preserve", "persona", "business"].includes(draft.rewriteMode)) &&
    (draft.rewriteModelPolicy === undefined || ["fast", "configured"].includes(draft.rewriteModelPolicy)) &&
    (draft.rewriteProfileVersion === undefined || Number.isInteger(draft.rewriteProfileVersion) && draft.rewriteProfileVersion >= 0) &&
    (draft.promptTemplateVersion == null || Number.isInteger(draft.promptTemplateVersion) && Number(draft.promptTemplateVersion) > 0) &&
    ["extractionSourceId", "transcriptionSourceId", "manualSourceId", "manualBaseTextId", "viewedSourceId", "viewedTextId"].every(key =>
      draft[key as keyof WorkDraft] === undefined || typeof draft[key as keyof WorkDraft] === "string") &&
    ["extractionBaseSourceId", "extractionBaseTextId"].every(key =>
      draft[key as keyof WorkDraft] == null || typeof draft[key as keyof WorkDraft] === "string") &&
    (draft.manualDirty === undefined || typeof draft.manualDirty === "boolean") &&
    (draft.sourceMode === undefined || ["link", "local"].includes(draft.sourceMode)) &&
    ["importRequestId", "importFileKey", "importFileName"].every(key => draft[key as keyof WorkDraft] === undefined || typeof draft[key as keyof WorkDraft] === "string") &&
    (draft.workspaceStep === undefined || ["extract", "rewrite"].includes(draft.workspaceStep)) &&
    (draft.extractionIntent === undefined || ["download", "transcribe", "paused", "complete"].includes(draft.extractionIntent)) &&
    (draft.editorBaseRevision === null || typeof draft.editorBaseRevision === "number") &&
    typeof draft.editorDirty === "boolean";
}
function initialDraft(detail: VideoCopyProjectDetail): WorkDraft {
  const current = detail.creation?.current_draft;
  return {
    sourceInput: "", product: detail.project.product || "", sellingPoints: detail.project.selling_points || "",
    audience: detail.project.audience || "", style: detail.project.style || "",
    targetSeconds: String(detail.project.target_seconds || 60), manualText: "", manualRequestId: "",
    targetWords: detail.project.target_words == null ? "" : String(detail.project.target_words),
    promptTemplateId: detail.project.prompt_template_id || "", promptTemplateVersion: detail.project.prompt_template_version ?? null,
    editorTitle: current?.title || "", editorBody: current?.body || "",
    editorCreationId: detail.creation?.id || "",
    editorBaseRevision: current?.number ?? null, editorDirty: false,
    downloadJobId: "", downloadRequestId: "", transcriptionJobId: detail.source?.transcription_job_id || "",
    transcriptionRequestId: "", rewriteRequestId: "", workspaceStep: current ? "rewrite" : "extract",
    manualSourceId: detail.source?.id || "", manualBaseTextId: "",
    transcriptionSourceId: detail.source?.id || "",
  };
}
function message(error: unknown) {
  return error instanceof Error ? error.message : "操作未完成，请重试。";
}
function time(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}
function duration(seconds?: number | null) {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}
function validTargetSeconds(value: string) {
  const seconds = Number(value);
  return value.trim() !== "" && Number.isInteger(seconds) && seconds >= 15 && seconds <= 600;
}
function validTargetWords(value: string, custom = false) {
  return value === "" && !custom || value.trim() !== "" && Number.isSafeInteger(Number(value)) && Number(value) > 0;
}
function bytes(value: number) {
  return value >= 1024 * 1024 ? `${(value / 1024 / 1024).toFixed(1)} MiB` : `${(value / 1024).toFixed(0)} KiB`;
}
const sourceNames: Record<VideoSourceText["kind"], string> = {
  post_caption: "平台发布文案", transcript: "视频语音转写", user_correction: "我的修订",
};
const downloadStatusNames: Record<VideoDownloadJob["status"], string> = {
  queued: "等待下载", running: "正在获取视频", succeeded: "视频已保存",
  failed: "下载失败", cancelled: "已取消", interrupted: "下载已中断",
};
const runStatusNames = {
  queued: "等待 WorkBuddy", running: "WorkBuddy 正在写稿", completed: "新稿已保存",
  failed: "仿写失败", cancelled: "仿写已取消", interrupted: "仿写已中断",
};
const runStageNames: Record<string, string> = {
  queued: "排队中", starting: "正在准备改写", preparing: "正在准备原文", reading_context: "读取原文",
  waiting: "正在等待正文", understanding: "正在整理原稿内容", thinking: "思考中", adjusting: "正在调整字数",
  generating: "生成新稿", reviewing: "正在核对文案", saving: "保存稿件版本", continuing: "正在继续生成并保存稿件", completed: "稿件已保存",
  failed: "本次改写未完成", cancelled: "已停止改写", interrupted: "本次改写已中断",
};
function StepBar({ reviewing }: { reviewing: boolean }) {
  const steps = ["提取文案", "改写文案", "配音与数字人", "成片配置", "最终视频"];
  return <>
    <ol className="vc-steps" aria-label="创作流程">
      {steps.map((name, index) => <li key={name} className={`${index === (reviewing ? 1 : 0) ? "current" : ""} ${index > 1 ? "future" : ""}`}>
        <span className="vc-step-number">{String(index + 1).padStart(2, "0")}</span>
        <span><strong>{name}</strong><small>{index > 1 ? "后续步骤" : index === (reviewing ? 1 : 0) ? "当前步骤" : index === 0 ? "已完成" : "下一步"}</small></span>
      </li>)}
    </ol>
    <div className="vc-step-compact">当前：{reviewing ? "02 改写文案" : "01 提取文案"}<span>先核对原文，再开始写稿</span></div>
  </>;
}

export default function VideoCopyStudio(props: Props) {
  return <VideoCopyStudioForUser key={props.userId} {...props} />;
}

function VideoCopyStudioForUser({ active, userId, onAuthError, onCreateVideo, onOpenMediaSettings, onWorkDirectory, onOpenProfile, intent, onIntentHandled, onBackToLearning, onStepChange, viewStep, embedded, referenceLayout, onProjectCreated, onWorkflowChange }: Props) {
  const selectedProject = useLocalDraft({ userId, kind: "video-copy-selected-project", initialValue: () => ({ id: "" }),
    validate: (value: unknown): value is { id: string } => Boolean(value && typeof value === "object" && typeof (value as { id?: unknown }).id === "string") });
  const [items, setItems] = useState<VideoCopyProjectSummary[]>([]);
  const [selected, setSelected] = useState(selectedProject.value.id);
  const [loaded, setLoaded] = useState(false);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useScopedError();
  const [error, setError] = useScopedError();
  const [busy, setBusy] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const createRequest = useRef("");
  const alive = useRef(true);
  const intentProject = useRef("");
  const workflowCallback = useRef(onWorkflowChange);
  workflowCallback.current = onWorkflowChange;
  const workspaceBridge = useRef<CopyWorkflowBridge | null>(null);
  const outerActions = useRef({ createProject, loadList: () => Promise.resolve() });
  const outerBusy = useRef(busy);
  outerBusy.current = busy;
  const newTask = useCallback(() => outerActions.current.createProject(), []);
  const openHistory = useCallback(() => { setHistoryOpen(true); void outerActions.current.loadList(); }, []);
  const publishWorkflow = useCallback((bridge: CopyWorkflowBridge) => {
    workspaceBridge.current = bridge;
    workflowCallback.current?.({ ...bridge, busy: bridge.busy || outerBusy.current,
      canNext: bridge.canNext && !outerBusy.current, newTask, openHistory });
  }, [newTask, openHistory]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!intent) return;
    intentProject.current = intent.project_id;
    setSelected(intent.project_id); setHistoryOpen(false);
  }, [intent?.token]);
  useEffect(() => { if (selected && selectedProject.value.id !== selected) selectedProject.update({ id: selected }); }, [selected]);
  const fail = useCallback((failure: unknown) => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    else if (alive.current) setError(failure);
  }, [onAuthError]);
  useEffect(() => {
    if (!referenceLayout) return;
    const bridge = workspaceBridge.current;
    if (bridge?.projectId === selected && selected) {
      publishWorkflow(bridge);
      return;
    }
    workflowCallback.current?.({ projectId: selected || null, step: viewStep || "extract",
      artifact: { label: "当前文案", state: "empty" }, statusText: selected ? "正在读取任务" : "未确认",
      canNext: false, busy: busy || Boolean(selected), next: noWorkflowAction, previous: noWorkflowAction,
      newTask, openHistory });
  }, [referenceLayout, selected, viewStep, busy, publishWorkflow, newTask, openHistory]);
  const loadList = useCallback(async () => {
    setListLoading(true); setListError("");
    try {
      const result = await api<{ items: VideoCopyProjectSummary[] }>("/video-copy/projects");
      if (!alive.current) return;
      setItems(result.items);
      setSelected(previous => intentProject.current || (result.items.some(item => item.id === previous) ? previous : result.items[0]?.id || ""));
      setLoaded(true);
    } catch (failure) {
      if (alive.current) setListError(failure);
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    } finally { if (alive.current) setListLoading(false); }
  }, [onAuthError]);
  outerActions.current = { createProject, loadList };
  useEffect(() => { if (active) void loadList(); }, [active, loadList]);
  useEffect(() => {
    if (!historyOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") setHistoryOpen(false); };
    window.addEventListener("keydown", close);
    return () => window.removeEventListener("keydown", close);
  }, [historyOpen]);
  async function createProject() {
    if (busy) return false;
    const requestId = createRequest.current || crypto.randomUUID();
    createRequest.current = requestId;
    setBusy(true); setError("");
    try {
      const result = await api<{ project: VideoCopyProject }>("/video-copy/projects", {
        method: "POST", body: JSON.stringify({ request_id: requestId, ...(referenceLayout ? { prompt_template_id: "builtin-general", prompt_template_version: 1 } : {}) }),
      });
      if (!alive.current) return false;
      createRequest.current = "";
      intentProject.current = "";
      setItems(previous => [result.project, ...previous.filter(item => item.id !== result.project.id)]);
      setSelected(result.project.id); setHistoryOpen(false);
      onProjectCreated?.(result.project.id);
      onStepChange?.("extract");
      return result.project.id;
    } catch (failure) { fail(failure); return false; }
    finally { if (alive.current) setBusy(false); }
  }
  return <div className={`vc-page${embedded ? " vc-embedded" : ""}${referenceLayout ? " vc-reference" : ""}`}>
    {!embedded && !referenceLayout && <header className="page-heading vc-heading">
      <div><h1>对标视频写稿</h1><p className="muted">提取原文 · 校对保存 · 改写文案</p></div>
      <div className="vc-heading-actions"><button type="button" className="secondary" onClick={() => { setHistoryOpen(true); void loadList(); }}>历史任务</button><button type="button" className="primary" disabled={busy} onClick={() => void createProject()}>{busy ? "正在创建…" : "＋ 新建任务"}</button></div>
    </header>}
    {embedded && !referenceLayout && <div className="vc-embedded-toolbar"><span>当前写稿任务</span><div className="vc-row"><button type="button" className="secondary" onClick={() => { setHistoryOpen(true); void loadList(); }}>写稿任务</button><button type="button" className="secondary" disabled={busy} onClick={() => void createProject()}>{busy ? "正在创建…" : "＋ 新建提取任务"}</button></div></div>}
    {error && <div className="alert error" role="alert">{error}</div>}
    {listError && <div className="alert error" role="alert">历史任务读取失败：{listError} <button type="button" className="text-button" onClick={() => void loadList()}>重试</button></div>}
    {selected ? <ProjectWorkspace key={selected} active={active} userId={userId} projectId={selected} onAuthError={onAuthError} onCreateVideo={onCreateVideo} onOpenMediaSettings={onOpenMediaSettings} onWorkDirectory={onWorkDirectory} onOpenProfile={onOpenProfile} intent={intent} onIntentHandled={onIntentHandled} onBackToLearning={onBackToLearning} onStepChange={onStepChange} viewStep={viewStep} embedded={embedded} referenceLayout={referenceLayout} onWorkflowChange={publishWorkflow} onProjectChanged={() => void loadList()} /> : referenceLayout ?
      <div className="vc-extraction"><div className="vc-extract-grid vc-reference-no-project" aria-busy={busy || listLoading}>
        <section className="panel vc-card vc-input-pane"><div className="vc-card-head"><h2>视频链接</h2></div><div className="vc-card-body">
          <div className="vc-reference-source-fields"><div className="vc-reference-link"><input aria-label="视频链接或分享内容" placeholder="请先开始新任务，再输入视频链接…" disabled /><button type="button" disabled>粘贴</button></div>
          <div className="vc-reference-or">或</div><button type="button" className="vc-reference-upload" disabled={busy || listLoading || Boolean(listError)} onClick={newTask}><img src={uploadIcon} alt="" /><span><strong>从音频或视频中提取文案</strong><small>开始新任务后，上传音频或视频</small></span></button>
          <button type="button" className="primary vc-extract-button" disabled={busy || listLoading || Boolean(listError)} onClick={newTask}>{busy ? "正在创建…" : listLoading && !loaded ? "正在读取任务…" : "开始新任务"}</button></div><PlatformShortcuts />
        </div></section><section className="panel vc-card vc-original-pane"><div className="vc-card-head"><h2>原文案</h2></div><div className="vc-original-body"><textarea className="vc-original-editor" aria-label="提取的原文案" readOnly placeholder="提取的文案会显示在这里…" /></div></section>
      </div></div> :
      <section className="panel vc-empty-project" aria-busy={listLoading}>
        <h2>{listLoading && !loaded ? "正在读取任务…" : "从一条参考视频开始"}</h2>
        <p className="muted">建立任务后，粘贴公开抖音作品的分享文案或链接。视频下载、转写和仿写稿会分别保存进度。</p>
        {loaded && !listError && <button type="button" className="primary" disabled={busy} onClick={() => void createProject()}>新建写稿任务</button>}
      </section>}
    {historyOpen && <div className="vc-drawer-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setHistoryOpen(false); }}>
      <aside className="vc-drawer" role="dialog" aria-modal="true" aria-labelledby="vc-history-heading">
        <div className="vc-drawer-heading"><h2 id="vc-history-heading">历史任务</h2><button type="button" className="secondary" onClick={() => setHistoryOpen(false)}>关闭</button></div>
        {listLoading && <p className="muted" role="status">正在读取…</p>}
        {!listLoading && !items.length && <p className="muted">还没有写稿任务。</p>}
        <div className="vc-history-list">{items.map(item => <button type="button" key={item.id} className={item.id === selected ? "vc-history-item selected" : "vc-history-item"} onClick={() => { intentProject.current = ""; setSelected(item.id); setHistoryOpen(false); onStepChange?.(item.current_creation_id ? "rewrite" : "extract"); }}>
          <strong>{item.product?.trim() || "未命名写稿任务"}</strong><span>{time(item.updated_at)} · {item.status || "待开始"}</span>
        </button>)}</div>
      </aside>
    </div>}
  </div>;
}

function ProjectWorkspace({ active, userId, projectId, onAuthError, onCreateVideo, onOpenMediaSettings, onWorkDirectory, onOpenProfile, onProjectChanged, intent, onIntentHandled, onBackToLearning, onStepChange, viewStep, embedded, referenceLayout, onWorkflowChange }: Props & { projectId: string; onProjectChanged: () => void }) {
  const [detail, setDetail] = useState<VideoCopyProjectDetail | null>(null);
  const [handoffBusy,setHandoffBusy]=useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useScopedError();
  const profileState = useRewriteProfile(active, userId, onAuthError);
  const profile = profileState.profile;
  const readSeq = useRef(0);
  const alive = useRef(true);
  const authenticationStopped = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; readSeq.current++; }; }, []);
  const refresh = useCallback(async (silent = false) => {
    const seq = ++readSeq.current;
    if (!silent) setLoading(true);
    try {
      const result = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`);
      if (!alive.current || seq !== readSeq.current) return;
      setDetail(result); setError("");
    } catch (failure) {
      if (alive.current && seq === readSeq.current) setError(failure);
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        authenticationStopped.current = true; onAuthError(failure);
      }
    } finally { if (alive.current && seq === readSeq.current) setLoading(false); }
  }, [onAuthError, projectId]);
  const acceptCreation = useCallback((value: CreationData) => {
    // Mutation responses are authoritative. Discard reads started before the
    // save, and update the editor and server version in the same React batch.
    readSeq.current++;
    setDetail(previous => previous?.project.current_creation_id === value.id &&
      (!previous.creation || previous.creation.version <= value.version)
      ? { ...previous, creation: value } : previous);
  }, []);
  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll(first: boolean) {
      await refresh(!first);
      if (!stopped && !authenticationStopped.current) timer = setTimeout(() => void poll(false), 3000);
    }
    void poll(true);
    return () => { stopped = true; readSeq.current++; clearTimeout(timer); };
  }, [active, refresh, intent?.token]);
  const loadingBridgeCallback = useRef(onWorkflowChange);
  loadingBridgeCallback.current = onWorkflowChange;
  useEffect(() => {
    if (!referenceLayout || detail) return;
    loadingBridgeCallback.current?.({ projectId, step: viewStep || "extract",
      artifact: { label: "当前文案", state: error ? "failed" : "empty" }, statusText: error ? "任务读取失败" : "正在读取任务",
      canNext: false, busy: loading, next: noWorkflowAction, previous: noWorkflowAction,
      newTask: noNewTask, openHistory: noWorkflowAction });
  }, [referenceLayout, projectId, viewStep, Boolean(detail), loading, error]);
  if (!detail) return <section className="panel vc-loading" aria-busy={loading}>{error ? <div role="alert">任务读取失败：{error} <button className="secondary" type="button" onClick={() => void refresh()}>重试</button></div> : "正在读取任务…"}</section>;
  return <>
    {error && <div className="alert error" role="alert">任务刷新失败：{error} <button type="button" className="text-button" onClick={() => void refresh()}>重试</button></div>}
    <TopicWorkflowStatus projectId={projectId} active={active} onAuthError={onAuthError} onReady={()=>onStepChange?.('rewrite')} onBusy={setHandoffBusy}/>
    <ProjectContent key={detail.project.id} handoffBusy={handoffBusy} active={active} userId={userId} detail={detail} profile={profile} profileState={profileState} refresh={refresh} onCreationSaved={acceptCreation} onProjectChanged={onProjectChanged} onAuthError={onAuthError} onCreateVideo={onCreateVideo} onOpenMediaSettings={onOpenMediaSettings} onWorkDirectory={onWorkDirectory} onOpenProfile={onOpenProfile} intent={intent} onIntentHandled={onIntentHandled} onBackToLearning={onBackToLearning} onStepChange={onStepChange} viewStep={viewStep} embedded={embedded} referenceLayout={referenceLayout} onWorkflowChange={onWorkflowChange} />
  </>;
}

function ProjectContent({ handoffBusy, active, userId, detail, profile, profileState, refresh, onCreationSaved, onProjectChanged, onAuthError, onCreateVideo, onOpenMediaSettings, onWorkDirectory, onOpenProfile, intent, onIntentHandled, onBackToLearning, onStepChange, viewStep, embedded, referenceLayout, onWorkflowChange }: Props & {
  handoffBusy:boolean; detail: VideoCopyProjectDetail; profile: IpProfileData | null;
  profileState: RewriteProfileState;
  onCreationSaved: (value: CreationData) => void;
  refresh: (silent?: boolean) => Promise<void>; onProjectChanged: () => void;
}) {
  const project = detail.project;
  const generatedOrigin = project.generated_origin;
  const scriptOrigin = project.script_origin;
  const source = detail.source;
  const textKindNames = { ...sourceNames, user_text: "我的稿件", ...(source?.media_type === "audio" ? { transcript: "音频语音转写" } : {}) };
  const confirm = useConfirmDialog(active);
  const confirmTaskFee = useTaskSpeechFees(active);
  const creation = detail.creation;
  const run = detail.run;
  const draft = useLocalDraft({ userId, kind: `video-copy:${project.id}`, initialValue: () => ({ ...initialDraft(detail), rewriteMode: (project as typeof project & {topic_rewrite_mode?:RewriteMode}).topic_rewrite_mode || readRewritePreference(userId) }), validate: isWorkDraft });
  const targetWords = draft.value.targetWords ?? (project.target_words == null ? "" : String(project.target_words));
  const promptTemplateId = draft.value.promptTemplateId ?? project.prompt_template_id ?? "";
  const promptTemplateVersion = draft.value.promptTemplateVersion === undefined ? project.prompt_template_version ?? null : draft.value.promptTemplateVersion;
  const handledIntent = useRef("");
  useEffect(() => {
    if (!intent || intent.project_id !== project.id || handledIntent.current === intent.token) return;
    handledIntent.current = intent.token;
    draft.update(previous => ({ ...previous, workspaceStep: intent.step }));
    if (!intent.navigation_only) onStepChange?.(intent.step);
    onIntentHandled?.(intent.token);
  }, [intent?.token, project.id]);
  const [downloadJob, setDownloadJob] = useState<VideoDownloadJob | null>(null);
  const pendingSourceAttachment = Boolean(downloadJob?.status === "succeeded" &&
    downloadJob.video_source_id && source?.id !== downloadJob.video_source_id &&
    draft.value.extractionIntent === "download");
  const [transcriptionJob, setTranscriptionJob] = useState<VideoTranscriptionJob | null>(null);
  const [asrStatus, setAsrStatus] = useState<VideoAsrStatus | null>(null);
  const [selectedTextId, setSelectedTextId] = useState(project.text_id || "");
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [busy, setBusy] = useState("");
  const [versionOpen, setVersionOpen] = useState(false);
  const [promptManagerOpen, setPromptManagerOpen] = useState(false);
  const [copyReviewOpen, setCopyReviewOpen] = useState(false);
  const [aiOptionsOpen, setAiOptionsOpen] = useState(false);
  const [rewriteUpdate, setRewriteUpdate] = useState<RewriteUpdate | null>(null);
  const [streamNotice, setStreamNotice] = useState("");
  const [scriptView, setScriptView] = useState({ runId: "", original: false });
  const [writingTemplates, setWritingTemplates] = useState<PromptTemplate[]>([]);
  const [templatesLoading, setTemplatesLoading] = useState(false);
  const [templateReadError, setTemplateReadError] = useScopedError();
  const [historyRevision, setHistoryRevision] = useState<CreationRevision | null>(null);
  const [previousCreation, setPreviousCreation] = useState<CreationData | null>(null);
  const [videoFailed, setVideoFailed] = useState(false);
  const [downloadReadError, setDownloadReadError] = useScopedError();
  const [transcriptionReadError, setTranscriptionReadError] = useScopedError();
  const pollError = [downloadReadError, transcriptionReadError].filter(Boolean).join("；");
  const setPollError = (value: string) => { setDownloadReadError(value); setTranscriptionReadError(value); };
  const [pollAttempt, setPollAttempt] = useState(0);
  const [authStopped, setAuthStopped] = useState(false);
  const [textVersionsOpen, setTextVersionsOpen] = useState(false);
  const [localFile, setLocalFile] = useState<File | null>(null);
  const [dropActive, setDropActive] = useState(false);
  const fileInput = useRef<HTMLInputElement>(null);
  const importController = useRef<AbortController | null>(null);
  const attaching = useRef(false);
  const attemptedAttach = useRef("");
  const startingAsr = useRef(false);
  const savingScript = useRef(false);
  const savingOriginal = useRef(false);
  const visibleView = useRef({ active, viewStep });
  visibleView.current = { active, viewStep };
  const lastSourceId = useRef(source?.id || "");
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; importController.current?.abort(); }; }, []);
  useEffect(() => {
    if (!active || !run || !["queued", "running"].includes(run.status)) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const runId = run.id;
    setRewriteUpdate(null); setStreamNotice("");
    async function connect() {
      try {
        for await (const update of streamRewrite(runId, controller.signal)) {
          if (controller.signal.aborted) return;
          setRewriteUpdate(update); setStreamNotice("");
          if (!["queued", "running"].includes(update.status)) { await refresh(true); return; }
        }
      } catch (failure) {
        if (controller.signal.aborted) return;
        if (failure instanceof ApiError && isAuthenticationError(failure)) { setAuthStopped(true); onAuthError(failure); return; }
        setStreamNotice("实时文字暂未更新，正在重新连接。已收到的稿件已保留。");
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void connect(), 1500);
    }
    void connect();
    return () => { controller.abort(); clearTimeout(timer); };
  }, [active, run?.id, run?.status, refresh, onAuthError]);
  useEffect(() => {
    const items = detail.texts?.length ? detail.texts : source?.texts || [];
    const sourceChanged = lastSourceId.current !== (source?.id || "");
    if (sourceChanged) {
      lastSourceId.current = source?.id || "";
      setVideoFailed(false); setTranscriptionJob(null);
    }
    const remembered = draft.value.viewedSourceId === source?.id ? draft.value.viewedTextId : "";
    setSelectedTextId(previous => {
      const latestTranscript = [...items].reverse().find(item => item.kind === "transcript");
      if (latestTranscript && !remembered && !draft.value.manualDirty && !draft.value.manualText &&
        items.find(item => item.id === previous)?.kind === "post_caption") return latestTranscript.id;
      if (!sourceChanged && items.some(item => item.id === previous)) return previous;
      return [remembered, project.text_id, [...items].reverse().find(item => item.kind === "transcript")?.id, items[0]?.id]
        .find(id => items.some(item => item.id === id)) || "";
    });
    if (draft.value.manualSourceId === undefined || (!draft.value.manualDirty && !draft.value.manualText && draft.value.manualSourceId !== source?.id))
      draft.update(previous => ({ ...previous, manualSourceId: source?.id || "", manualBaseTextId: "", manualRequestId: "" }));
  }, [source?.id, project.text_id, detail.texts, source?.texts]);
  useEffect(() => {
    if (run && !["queued", "running"].includes(run.status))
      setNotice("");
  }, [run?.id, run?.status]);
  useEffect(() => {
    const current = creation?.current_draft;
    if (!creation || !current || draft.value.editorDirty ||
      (draft.value.editorCreationId === creation.id && draft.value.editorBaseRevision === current.number)) return;
    draft.update(previous => ({ ...previous, editorTitle: current.title, editorBody: current.body,
      editorCreationId: creation.id, editorBaseRevision: current.number, editorDirty: false }));
  }, [creation?.id, creation?.current_draft?.number, creation?.current_draft?.body, creation?.current_draft?.title]);
  const fail = useCallback((failure: unknown) => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) {
      setAuthStopped(true); onAuthError(failure);
    }
    else if (alive.current) setError(failure);
  }, [onAuthError]);
  const candidateControl = useRewriteCandidate({ userId, projectId: project.id, onError: fail, onApplied: async action => {
    const fresh = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(project.id)}`);
    if (!alive.current) return;
    if (action !== "discard" && fresh.creation?.current_draft) {
      const revision = fresh.creation.current_draft;
      draft.update(previous => ({ ...previous, editorTitle: revision.title, editorBody: revision.body,
        editorCreationId: fresh.creation!.id, editorBaseRevision: revision.number, editorDirty: false }));
      onCreationSaved(fresh.creation);
    }
    await refresh(true);
  } });
  const reloadWritingTemplates = useCallback(async () => {
    setTemplatesLoading(true); setTemplateReadError("");
    try { const result = await writingApi.templates("writing"); if (alive.current) setWritingTemplates(result.items.filter(item => !item.archived)); }
    catch (failure) { if (alive.current) setTemplateReadError(failure); if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure); }
    finally { if (alive.current) setTemplatesLoading(false); }
  }, [fail]);
  useEffect(() => { if (active && !authStopped) void reloadWritingTemplates(); }, [active, authStopped, reloadWritingTemplates]);
  const change = <K extends keyof WorkDraft,>(key: K, value: WorkDraft[K]) => draft.update(previous => ({
    ...previous, [key]: value,
    ...(key === "sourceInput" ? { downloadRequestId: "" } : {}),
    ...(key === "manualText" ? { manualRequestId: "" } : {}),
    ...(["product", "sellingPoints", "audience", "style", "targetSeconds", "targetWords", "promptTemplateId", "promptTemplateVersion", "rewriteMode", "rewriteModelPolicy"].includes(key) ? { rewriteRequestId: "", rewriteProfileVersion: undefined } : {}),
  }));
  async function saveInputs(overrides: { source_id?: string | null; text_id?: string | null } = {}, expectedVersion = project.version) {
    if (authStopped) throw new Error("登录状态需要重新核验，请重新登录后继续。");
    if (draft.status.state === "conflict") throw new Error("另一窗口已更新本机草稿，请先核对冲突，当前输入仍保留。");
    const current = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(project.id)}`);
    const sourceOnly = Object.keys(overrides).length > 0;
    // A selection may carry forward unrelated fresh business fields, but must never
    // silently replace a source/text selection changed by another window.
    if (sourceOnly && (current.project.source_id !== project.source_id || current.project.text_id !== project.text_id)) {
      await refresh(true);
      throw new ApiError(409, "source_selection_changed", "另一窗口已更新来源或所选原文。已读取最新状态，请核对后重新操作；你的校正内容仍保留。");
    }
    if (!sourceOnly && current.project.version !== expectedVersion) {
      await refresh(true);
      throw new ApiError(409, "project_version_changed", "任务已被更新。请核对最新资料后重新保存；你的输入仍保留。");
    }
    const form = draft.value;
    if (!sourceOnly && !validTargetWords(targetWords, draft.value.targetWordsCustom)) throw new Error("参考字数需为正整数，或选择参考原文。");
    const enteredSeconds = Number(form.targetSeconds);
    // Source selection remains possible while the duration field is incomplete.
    const targetSeconds = Number.isInteger(enteredSeconds) && enteredSeconds >= 15 && enteredSeconds <= 600
      ? enteredSeconds : current.project.target_seconds;
    const body = {
      expected_version: current.project.version,
      source_id: Object.prototype.hasOwnProperty.call(overrides, "source_id") ? overrides.source_id : current.project.source_id,
      text_id: Object.prototype.hasOwnProperty.call(overrides, "text_id") ? overrides.text_id : current.project.text_id,
      product: sourceOnly ? current.project.product : form.product.trim(),
      selling_points: sourceOnly ? current.project.selling_points : form.sellingPoints.trim(),
      audience: sourceOnly ? current.project.audience : form.audience.trim(),
      style: sourceOnly ? current.project.style : form.style.trim(),
      target_seconds: sourceOnly ? current.project.target_seconds : targetSeconds,
      ...(sourceOnly ? {
        ...(current.project.target_words !== undefined ? { target_words: current.project.target_words } : {}),
        ...(current.project.prompt_template_id ? { prompt_template_id: current.project.prompt_template_id, prompt_template_version: current.project.prompt_template_version ?? null } : {}),
      } : {
        ...(draft.value.targetWords !== undefined || project.target_words !== undefined ? { target_words: targetWords === "" ? null : Number(targetWords) } : {}),
        ...(promptTemplateId || draft.value.promptTemplateId !== undefined || project.prompt_template_id !== undefined ? { prompt_template_id: promptTemplateId, prompt_template_version: promptTemplateVersion } : {}),
      }),
    };
    const result = await api<{ project: VideoCopyProject }>(`/video-copy/projects/${encodeURIComponent(project.id)}/inputs`, {
      method: "PUT", body: JSON.stringify(body),
    });
    await refresh(true); onProjectChanged();
    return result.project;
  }
  useEffect(() => {
    if (!active || authStopped || !draft.value.downloadJobId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(draft.value.downloadJobId)}`);
        if (!stopped) { setDownloadJob(result.job); setDownloadReadError(""); }
        if (!stopped && ["queued", "running"].includes(result.job.status)) timer = setTimeout(() => void poll(), 2500);
      } catch (failure) {
        if (stopped) return;
        if (failure instanceof ApiError && isAuthenticationError(failure)) { fail(failure); return; }
        setDownloadReadError(failure);
        if (!(failure instanceof ApiError) || failure.status === 0 || failure.status >= 500)
          timer = setTimeout(() => void poll(), 5000);
      }
    }
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, authStopped, draft.value.downloadJobId, pollAttempt, fail]);
  useEffect(() => {
    if (!active || authStopped || !source?.id) return;
    const jobId = source.transcription_job_id || (draft.value.transcriptionSourceId === source.id ? draft.value.transcriptionJobId : "");
    if (!jobId) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(source!.id)}/transcriptions/${encodeURIComponent(jobId!)}`);
        if (stopped) return;
        setTranscriptionJob(result.job); setTranscriptionReadError("");
        if (["queued", "running"].includes(result.job.status)) timer = setTimeout(() => void poll(), 3000);
        else {
          if (draft.value.extractionSourceId === source?.id && draft.value.extractionIntent === "transcribe")
            draft.update(previous => ({ ...previous, extractionIntent: result.job.status === "succeeded" ? "complete" : "paused" }));
          await refresh(true);
        }
      } catch (failure) {
        if (stopped) return;
        if (failure instanceof ApiError && isAuthenticationError(failure)) { fail(failure); return; }
        setTranscriptionReadError(failure);
        if (!(failure instanceof ApiError) || failure.status === 0 || failure.status >= 500)
          timer = setTimeout(() => void poll(), 5000);
      }
    }
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, authStopped, source?.id, source?.transcription_job_id, source?.transcription_status, draft.value.transcriptionJobId, draft.value.transcriptionSourceId, pollAttempt, fail, refresh]);
  useEffect(() => {
    if (!active || authStopped || draft.status.state === "conflict" || draft.value.extractionIntent !== "download" || !downloadJob || downloadJob.status !== "succeeded" || !downloadJob.video_source_id ||
      source?.id === downloadJob.video_source_id || attemptedAttach.current === downloadJob.id || attaching.current) return;
    if (draft.value.extractionBaseSourceId !== undefined &&
      (project.source_id !== draft.value.extractionBaseSourceId || project.text_id !== draft.value.extractionBaseTextId)) {
      draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
      setError("提取期间，另一窗口已更改来源或原文。新素材已保留，请核对后手动关联。");
      return;
    }
    attaching.current = true; attemptedAttach.current = downloadJob.id;
    void saveInputs({ source_id: downloadJob.video_source_id, text_id: null })
      .then(() => { if (alive.current) {
        draft.update(previous => ({ ...previous, extractionSourceId: downloadJob.video_source_id || "",
          extractionIntent: previous.extractionIntent === "download" ? "transcribe" : previous.extractionIntent,
          transcriptionJobId: "", transcriptionRequestId: "", transcriptionSourceId: downloadJob.video_source_id || "" }));
      } })
      .catch(fail).finally(() => { attaching.current = false; });
  }, [active, authStopped, draft.status.state, draft.value.extractionIntent, downloadJob?.id, downloadJob?.status, downloadJob?.video_source_id, source?.id]);
  useEffect(() => {
    if (draft.value.extractionIntent === "download" && downloadJob?.status === "succeeded" &&
      source?.id === downloadJob.video_source_id && !attaching.current)
      draft.update(previous => ({ ...previous, extractionIntent: "transcribe", extractionSourceId: source!.id,
        transcriptionSourceId: source!.id, transcriptionJobId: source!.transcription_job_id || "", transcriptionRequestId: "" }));
  }, [draft.value.extractionIntent, downloadJob?.status, downloadJob?.video_source_id, source?.id]);
  useEffect(() => {
    if (!active || authStopped || busy || startingAsr.current || draft.status.state === "conflict" || !source ||
      draft.value.extractionSourceId !== source.id || draft.value.extractionIntent !== "transcribe") return;
    if (["queued", "running"].includes(source.transcription_status) ||
      (draft.value.transcriptionSourceId === source.id && draft.value.transcriptionJobId)) return;
    if (source.transcription_status === "succeeded") {
      draft.update(previous => ({ ...previous, extractionIntent: "complete" })); return;
    }
    void startTranscription();
  }, [active, authStopped, busy, source?.id, source?.transcription_status, draft.value.extractionIntent,
    draft.value.extractionSourceId, draft.value.transcriptionJobId, draft.status.state]);
  async function startDownload() {
    if (busy || authStopped || draft.status.state === "conflict" || !draft.value.sourceInput.trim() || (downloadJob && ["queued", "running"].includes(downloadJob.status))) return;
    if (draft.value.manualDirty || draft.value.manualText.trim()) {
      setError("请先保存或放弃当前校正，再提取另一条视频。"); return;
    }
    setBusy("download"); setError(""); setNotice("");
    const requestId = draft.value.downloadRequestId || crypto.randomUUID();
    draft.update(previous => ({ ...previous, downloadRequestId: requestId, extractionIntent: "download",
      downloadJobId: "", extractionSourceId: "", extractionBaseSourceId: project.source_id, extractionBaseTextId: project.text_id,
      transcriptionJobId: "", transcriptionRequestId: "", transcriptionSourceId: "", workspaceStep: "extract" }));
    setDownloadJob(null); setTranscriptionJob(null); setPollError(""); attemptedAttach.current = "";
    try {
      const result = await api<{ job: VideoDownloadJob }>("/media/video-downloads", {
        method: "POST", body: JSON.stringify({ request_id: requestId, source_input: draft.value.sourceInput.trim(), origin_project_id: project.id }),
      });
      if (!alive.current) return;
      setDownloadJob(result.job);
      draft.update(previous => ({ ...previous, downloadJobId: result.job.id, downloadRequestId: "" }));
    } catch (failure) {
      if (alive.current) draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
      fail(failure);
    }
    finally { if (alive.current) setBusy(""); }
  }
  function chooseLocalFile(file: File | null) {
    if (!file || busy || authStopped) return;
    const issue = mediaFileIssue(file);
    if (issue) { setError(issue); return; }
    const key = `${file.name}:${file.size}:${file.lastModified}`;
    setLocalFile(file); setError("");
    draft.update(previous => ({ ...previous, sourceMode: "local", importFileName: file.name, importFileKey: key,
      importRequestId: previous.importFileKey === key ? previous.importRequestId : "" }));
  }
  async function startImport() {
    if (!localFile || busy || authStopped || draft.status.state === "conflict" || activeDownload || activeAsr) return;
    if (draft.value.manualDirty || draft.value.manualText.trim()) { setError("请先保存或放弃当前校正，再提取另一份音视频。"); return; }
    const file = localFile;
    const requestId = draft.value.importRequestId || crypto.randomUUID();
    const controller = new AbortController(); importController.current = controller;
    setBusy("import"); setError(""); setNotice(""); setDownloadJob(null); setTranscriptionJob(null); setPollError(""); attemptedAttach.current = "";
    draft.update(previous => ({ ...previous, importRequestId: requestId, extractionIntent: "download", downloadJobId: "", extractionSourceId: "",
      extractionBaseSourceId: project.source_id, extractionBaseTextId: project.text_id, transcriptionJobId: "", transcriptionRequestId: "", transcriptionSourceId: "", workspaceStep: "extract" }));
    try {
      const result = { job: await importVideoSource(file, requestId, controller.signal, project.id) };
      if (!alive.current) return;
      setDownloadJob(result.job);
      draft.update(previous => ({ ...previous, downloadJobId: result.job.id, importRequestId: "", downloadRequestId: "" }));
    } catch (failure) {
      if (!alive.current) return;
      draft.update(previous => ({ ...previous, extractionIntent: "paused", ...(failure instanceof ApiError && failure.code === "upload_restart_required" ? { importRequestId: "" } : {}) }));
      if (controller.signal.aborted) setNotice("已取消等待上传。若文件已被服务接收，再次提取同一文件会核对原请求，避免重复导入。");
      else if (failure instanceof ApiError && failure.code === "upload_restart_required") setError("上次上传未完成。已准备新的上传请求，请再次点击「提取文案」。");
      else if (failure instanceof TypeError) setError("上传连接中断，文件选择和请求已保留。请再次点击「提取文案」核对并继续。");
      else fail(failure);
    } finally { if (importController.current === controller) importController.current = null; if (alive.current) setBusy(""); }
  }
  async function openSourceBrowser() {
    if (!downloadJob || busy || authStopped) return;
    setBusy("source-browser"); setError("");
    try {
      const result = await api<{ status: string; message: string }>(`/media/video-downloads/${encodeURIComponent(downloadJob.id)}/browser`, { method: "POST" });
      if (alive.current) setNotice(result.message);
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function cancelDownload() {
    if (!downloadJob || busy) return;
    setBusy("cancel-download"); setError("");
    draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
    try {
      const result = await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(downloadJob.id)}/cancel`, { method: "POST" });
      if (alive.current) setDownloadJob(result.job);
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function retryDownload() {
    if (!downloadJob || busy || authStopped || draft.status.state === "conflict") return;
    setBusy("retry-download"); setError(""); setNotice("");
    const requestId = draft.value.downloadRequestId || crypto.randomUUID();
    draft.update(previous => ({ ...previous, downloadRequestId: requestId, extractionIntent: "download",
      extractionBaseSourceId: project.source_id, extractionBaseTextId: project.text_id }));
    try {
      const result = await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(downloadJob.id)}/retry`, {
        method: "POST", body: JSON.stringify({ request_id: requestId }),
      });
      if (!alive.current) return;
      setDownloadJob(result.job);
      draft.update(previous => ({ ...previous, downloadJobId: result.job.id, downloadRequestId: "" }));
      attemptedAttach.current = "";
    } catch (failure) {
      if (alive.current) draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
      fail(failure);
    }
    finally { if (alive.current) setBusy(""); }
  }
  async function startTranscription() {
    if (!source?.asset_id || busy || authStopped || startingAsr.current || pendingSourceAttachment || draft.status.state === "conflict") return;
    if (asrStatus?.available === false) {
      draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
      return;
    }
    startingAsr.current = true;
    setBusy("transcription"); setError(""); setNotice("");
    const requestId = (draft.value.transcriptionSourceId === source.id ? draft.value.transcriptionRequestId : "") || crypto.randomUUID();
    draft.update(previous => ({ ...previous, extractionIntent: "transcribe", extractionSourceId: source.id,
      transcriptionSourceId: source.id, transcriptionRequestId: requestId }));
    try {
      if (!await confirmTaskFee({ scope: 'video', source_id: source.id, request_id: requestId, operations: ['speech_transcribe'] }, '解析视频')) {
        draft.update(previous => ({ ...previous, extractionIntent: 'paused', transcriptionRequestId: '' })); return;
      }
      const result = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(source.id)}/transcriptions`, {
        method: "POST", body: JSON.stringify({ request_id: requestId, origin_project_id: project.id }),
      });
      if (!alive.current) return;
      setTranscriptionJob(result.job);
      draft.update(previous => ({ ...previous, transcriptionJobId: result.job.id, transcriptionSourceId: source.id, transcriptionRequestId: "" }));
      await refresh(true);
    } catch (failure) {
      if (alive.current) draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
      fail(failure);
    }
    finally { startingAsr.current = false; if (alive.current) setBusy(""); }
  }
  async function cancelTranscription() {
    const jobId = source?.transcription_job_id || draft.value.transcriptionJobId;
    if (!source || !jobId || busy) return;
    setBusy("cancel-transcription"); setError("");
    draft.update(previous => ({ ...previous, extractionIntent: "paused" }));
    try {
      const result = await api<{ job: VideoTranscriptionJob }>(
        `/media/video-sources/${encodeURIComponent(source.id)}/transcriptions/${encodeURIComponent(jobId)}/cancel`,
        { method: "POST" },
      );
      if (alive.current) setTranscriptionJob(result.job);
      await refresh(true);
      if (alive.current) setNotice(result.job.status === "succeeded" ? "转写已完成，原文已经保存。" :
        result.job.status === "cancelled" ? "本次语音转写已取消，已保存的素材和文字仍保留。" :
        result.job.status === "failed" ? `转写已失败：${result.job.error?.message || "请重新提取。"}` :
        result.job.status === "interrupted" ? "转写已中断，素材仍保留，可重新提取。" : "取消请求已提交，正在等待转写任务停止。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function deleteLocalVideo() {
    if (!source?.asset_id || source.file_cleanup_status !== "available" || busy || pendingSourceAttachment) return;
    const target = { id: source.id, assetId: source.asset_id };
    const mediaName = source.media_type === "audio" ? "音频" : "视频";
    const accepted = await confirm({
      title: `删除本地${mediaName}？`, message: source.platform === "local" ? "这会删除工作台保存的素材副本，不会修改导入前的原文件。" : "这会删除工作台下载的这份视频文件。",
      details: ["来源文字、语音转写和我的修订会保留。", "写稿任务与已保存的稿件版本会保留。", `删除后无法继续播放工作台内的${mediaName}，需要重新导入或下载。`],
      confirmLabel: `删除本地${mediaName}`, cancelLabel: `保留${mediaName}`, tone: "danger",
    });
    if (!accepted || !alive.current) return;
    setBusy("delete-video"); setError(""); setNotice("");
    try {
      const latest = await api<{ source: { asset_id: string | null; file_cleanup_status?: string } }>(`/media/video-sources/${encodeURIComponent(target.id)}`);
      if (latest.source.asset_id !== target.assetId || latest.source.file_cleanup_status !== "available")
        throw new Error("素材状态已变化，请刷新任务后重试。");
      const result = await api<{ source: { file_cleanup_status: string; file_cleanup_error?: string | null } }>(
        `/media/video-sources/${encodeURIComponent(target.id)}/file`, { method: "DELETE" },
      );
      await refresh(true); onProjectChanged();
      if (alive.current) setNotice(result.source.file_cleanup_status === "removed"
        ? "本地素材副本已删除；来源文字、任务历史和稿件仍保留。"
        : result.source.file_cleanup_error || "素材清理已提交，请查看最新状态。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function saveManualText() {
    if (!source || busy || savingOriginal.current || pendingSourceAttachment || draft.value.manualSourceId !== source.id || !draft.value.manualText.trim()) return false;
    savingOriginal.current = true; setBusy("manual"); setError("");
    const requestId = draft.value.manualRequestId || crypto.randomUUID();
    if (!draft.value.manualRequestId) change("manualRequestId", requestId);
    try {
      const result = await api<{ text: VideoSourceText }>(`/media/video-sources/${encodeURIComponent(source.id)}/texts`, {
        method: "POST", body: JSON.stringify({ request_id: requestId, text: draft.value.manualText.trim(), base_text_id: draft.value.manualBaseTextId || null }),
      });
      await saveInputs({ text_id: result.text.id });
      if (!alive.current) return false;
      const saved = draft.update(previous => ({ ...previous, manualText: "", manualDirty: false, manualRequestId: "", manualBaseTextId: "",
        viewedTextId: result.text.id, viewedSourceId: source.id })); setSelectedTextId(result.text.id);
      if (!saved) throw new Error("校正已保存，当前草稿仍需核对，请保留本页并重试。");
      setNotice("我的修订已保存为独立文字版本，并确认为本次仿写依据。");
      return true;
    } catch (failure) { fail(failure); return false; }
    finally { savingOriginal.current = false; if (alive.current) setBusy(""); }
  }
  async function confirmText() {
    if (!source || !selectedTextId || busy || savingOriginal.current || pendingSourceAttachment) return false;
    savingOriginal.current = true; setBusy("text"); setError("");
    try {
      await saveInputs({ text_id: selectedTextId });
      if (alive.current) setNotice("已确认原文版本；WorkBuddy 只会读取这份选定文字。");
      return alive.current;
    } catch (failure) { fail(failure); return false; }
    finally { savingOriginal.current = false; if (alive.current) setBusy(""); }
  }
  async function saveSettings() {
    if (busy || pendingSourceAttachment) return;
    setBusy("settings"); setError("");
    try {
      if (!referenceLayout && !validTargetSeconds(draft.value.targetSeconds)) throw new Error("目标时长需为 15–600 秒。");
      if (!validTargetWords(targetWords, draft.value.targetWordsCustom)) throw new Error("参考字数需为正整数。");
      await saveInputs();
      if (alive.current) setNotice("本次业务资料已保存，不会改动正式 IP 档案。");
    }
    catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function startRewrite() {
    if (workflowBusy || workflowBlocked || savingScript.current || pendingSourceAttachment || (!scriptOrigin && !generatedOrigin && (!source || !project.text_id))) return;
    let expectedVersion = project.version;
    if (draft.value.editorDirty || !creation?.current_draft) {
      const saved = await persistVisibleScript(false);
      if (!saved) return;
      expectedVersion = saved.project.version;
    }
    setBusy("rewrite"); setError(""); setNotice("");
    const requestId = draft.value.rewriteRequestId || crypto.randomUUID();
    const usesProfile = draft.value.rewriteMode === "persona" || draft.value.rewriteMode === "business";
    const profileVersion = draft.value.rewriteRequestId ? draft.value.rewriteProfileVersion : usesProfile ? profile?.version || 0 : undefined;
    try {
      if (!draft.value.rewriteRequestId && usesProfile && profileState.status !== "ready") throw new Error("请先读取我的人设后继续。");
      if (!draft.value.rewriteRequestId && draft.value.rewriteMode === "persona" && !profile) throw new Error("请先保存我的人设，或选择保留原意改写。");
      if (!referenceLayout && !validTargetSeconds(draft.value.targetSeconds)) throw new Error("目标时长需为 15–600 秒。");
      if (!validTargetWords(targetWords, draft.value.targetWordsCustom)) throw new Error("参考字数需为正整数。");
      await saveInputs({}, expectedVersion);
      if (!draft.value.rewriteRequestId) draft.update(previous => ({ ...previous, rewriteRequestId: requestId, rewriteProfileVersion: profileVersion }));
      await api(`/video-copy/projects/${encodeURIComponent(project.id)}/rewrite`, {
        method: "POST", body: JSON.stringify({ request_id: requestId, candidate_mode: true, rewrite_mode: draft.value.rewriteMode || "preserve",
          model_policy: draft.value.rewriteModelPolicy,
          ...(profileVersion !== undefined ? { expected_profile_version: profileVersion } : {}) }),
      });
      if (!alive.current) return;
      change("rewriteRequestId", "");
      setNotice("");
      await refresh(true);
    } catch (failure) {
      if (failure instanceof ApiError && ["profile_required", "profile_version_conflict"].includes(failure.code)) {
        draft.update(previous => ({ ...previous, rewriteRequestId: "", rewriteProfileVersion: undefined }));
        profileState.reload();
      }
      fail(failure);
    }
    finally { if (alive.current) setBusy(""); }
  }
  async function recoverPartialBody() {
    if (!run?.preview_body || workflowBusy || workflowBlocked || editorOutdated) return;
    if (draft.value.editorDirty && !await confirm({ title: "恢复已生成文字？", message: "当前有未保存的编辑，请先复制需要保留的内容。", confirmLabel: "恢复文字", cancelLabel: "继续编辑" })) return;
    if (!alive.current) return;
    draft.update(previous => ({ ...previous, editorBody: run.preview_body!, editorDirty: true }));
    setNotice("已恢复到编辑区，请补全并核对后再继续。");
  }
  async function cancelRewrite() {
    if (!run || busy) return;
    setBusy("cancel-rewrite"); setError("");
    try {
      await api(`/video-copy/runs/${encodeURIComponent(run.id)}/cancel`, { method: "POST" });
      await refresh(true); setNotice("已请求取消本次仿写。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function loadCurrentEditor() {
    const current = creation?.current_draft;
    if (!creation || !current) return;
    if (draft.value.editorDirty) {
      const accepted = await confirm({
        title: "载入最新稿件？",
        message: "当前未保存的编辑会从本地草稿中移除，请先复制需要保留的文字。",
        confirmLabel: "载入最新稿件", cancelLabel: "保留我的编辑", tone: "danger",
      });
      if (!accepted || !alive.current) return;
    }
    draft.update(previous => ({ ...previous, editorTitle: current.title, editorBody: current.body,
      editorCreationId: creation.id, editorBaseRevision: current.number, editorDirty: false }));
    setNotice(`已载入当前稿件第 ${current.number} 版。`);
  }
  async function saveDraft() {
    const current = creation?.current_draft;
    if (!creation || !current || busy || pendingSourceAttachment || authStopped || draft.status.state === "conflict" ||
      draft.value.editorCreationId !== creation.id || draft.value.editorBaseRevision !== current.number ||
      !draft.value.editorBody.trim() || !draft.value.editorTitle.trim()) return null;
    setBusy("save-draft"); setError("");
    try {
      const result = await api<{ creation: CreationData }>(`/creations/${encodeURIComponent(creation.id)}/draft`, {
        method: "PUT", body: JSON.stringify({
          expected_version: creation.version, title: draft.value.editorTitle.trim(), body: draft.value.editorBody.trim(),
          notes: current.notes, source_refs: current.source_refs,
        }),
      });
      if (!alive.current) return;
      const saved = result.creation.current_draft;
      onCreationSaved(result.creation);
      draft.update(previous => ({ ...previous, editorTitle: saved?.title || previous.editorTitle,
        editorBody: saved?.body || previous.editorBody, editorCreationId: result.creation.id,
        editorBaseRevision: saved?.number ?? previous.editorBaseRevision,
        editorDirty: false }));
      setNotice("修改已保存为新的稿件版本。");
      return result.creation;
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
    return null;
  }
  async function approveDraft() {
    const current = creation?.current_draft;
    if (!creation || !current || busy || pendingSourceAttachment || authStopped || draft.status.state === "conflict" || activeRun || project.is_input_stale ||
      !draft.value.editorTitle.trim() || !draft.value.editorBody.trim() || draft.value.editorCreationId !== creation.id ||
      draft.value.editorBaseRevision !== current.number) return;
    const savedCreation = draft.value.editorDirty ? await saveDraft() : creation;
    if (!savedCreation || !alive.current) return;
    setBusy("approve"); setError("");
    try {
      // Re-read after saving so a concurrent input or revision change cannot be confirmed silently.
      const latest = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(project.id)}`);
      if (latest.project.is_input_stale || latest.creation?.id !== savedCreation.id || latest.creation.version !== savedCreation.version)
        throw new Error("稿件或原文已更新，请核对最新状态后重新确认。");
      const result = await api<{ creation: CreationData }>(`/creations/${encodeURIComponent(savedCreation.id)}/approve`, {
        method: "POST", body: JSON.stringify({ expected_version: savedCreation.version }),
      });
      if (!alive.current) return;
      onCreationSaved(result.creation);
      setNotice("当前口播稿已确认，尚未制作视频或发布。");
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }
  async function persistVisibleScript(approve: boolean) {
    if (savingScript.current || workflowBusy || workflowBlocked || editorOutdated || !visibleScript.trim()) return null;
    const payload = JSON.stringify({ expected_version: project.version,
      expected_creation_id: creation?.id || null, expected_creation_version: creation?.version || null,
      body: visibleScript, approve });
    const remembered = draft.value.scriptSaveRequest;
    const request = remembered?.payload === payload ? remembered : { id: crypto.randomUUID(), payload };
    if (!draft.update(previous => ({ ...previous, scriptSaveRequest: request }))) return null;
    savingScript.current = true; setBusy("save-script"); setError(""); setNotice("");
    try {
      const save = () => api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(project.id)}/script`, {
        method: "POST", body: JSON.stringify({ ...JSON.parse(request.payload), request_id: request.id }),
      });
      // A lost response must retry the same request, never create another revision.
      const saved = await save().catch(failure => {
        if (failure instanceof ApiError && failure.status === 0) return save();
        throw failure;
      });
      if (!alive.current) return null;
      const nextCreation = saved.creation;
      const revision = nextCreation?.current_draft;
      if (!nextCreation || !revision || revision.body !== visibleScript || approve && nextCreation.approved_revision !== revision.number)
        throw new Error("稿件保存结果尚未确认，请保留正文并重试。");
      onCreationSaved(nextCreation);
      draft.update(previous => ({ ...previous, editorTitle: revision.title, editorBody: revision.body,
        editorCreationId: nextCreation.id, editorBaseRevision: revision.number, editorDirty: false }));
      await refresh(true);
      return { creation: nextCreation, project: saved.project };
    } catch (failure) { fail(failure); return null; }
    finally { savingScript.current = false; if (alive.current) setBusy(""); }
  }
  async function continueWithScript() {
    const saved = (await persistVisibleScript(true))?.creation;
    if (saved?.current_draft && alive.current && visibleView.current.active && visibleView.current.viewStep !== "extract")
      onCreateVideo({ creation_id: saved.id, revision: saved.current_draft.number,
        script: saved.current_draft.body, title: saved.current_draft.title });
  }
  async function reviewVisibleScript() {
    if (await persistVisibleScript(false) && alive.current) setCopyReviewOpen(true);
  }
  async function loadRevision(number: number) {
    if (!creation) return;
    setHistoryRevision(null);
    setPreviousCreation(null);
    try {
      const result = await api<{ revision: CreationRevision }>(`/creations/${encodeURIComponent(creation.id)}/revisions/${number}`);
      if (alive.current) setHistoryRevision(result.revision);
    } catch (failure) { fail(failure); }
  }
  async function loadPreviousCreation(creationId: string) {
    setHistoryRevision(null); setPreviousCreation(null);
    try {
      const result = await api<{ creation: CreationData }>(`/creations/${encodeURIComponent(creationId)}`);
      if (alive.current) setPreviousCreation(result.creation);
    } catch (failure) { fail(failure); }
  }
  const textItems = detail.texts?.length ? detail.texts : source?.texts || [];
  const chosenText = textItems.find(text => text.id === project.text_id);
  const viewedText = textItems.find(text => text.id === selectedTextId);
  const activeDownload = downloadJob && ["queued", "running"].includes(downloadJob.status);
  const activeRun = run && ["queued", "running"].includes(run.status);
  const activeAsr = Boolean(source && (["queued", "running"].includes(source.transcription_status) ||
    (draft.value.transcriptionSourceId === source.id && transcriptionJob && ["queued", "running"].includes(transcriptionJob.status))));
  const extracting = !scriptOrigin && (viewStep || draft.value.workspaceStep || (creation?.current_draft ? "rewrite" : "extract")) === "extract";
  useEffect(() => {
    if (active && scriptOrigin && viewStep === "extract") onStepChange?.("rewrite");
  }, [active, project.id, Boolean(scriptOrigin), viewStep]);
  const hasCorrection = Boolean(draft.value.manualDirty || draft.value.manualText);
  const correctionElsewhere = hasCorrection && draft.value.manualSourceId !== source?.id;
  const correctionDirty = hasCorrection && draft.value.manualSourceId === source?.id;
  const viewingUnchosen = Boolean(viewedText && project.text_id !== viewedText.id);
  const originalLocked = Boolean(busy || activeDownload || pendingSourceAttachment || authStopped || draft.status.state === "conflict");
  const transcript = [...textItems].reverse().find(item => item.kind === "transcript");
  const settingsChanged = (project.product !== draft.value.product.trim() || project.selling_points !== draft.value.sellingPoints.trim() ||
    project.audience !== draft.value.audience.trim() || project.style !== draft.value.style.trim() ||
    project.target_seconds !== Number(draft.value.targetSeconds) || !validTargetWords(targetWords, draft.value.targetWordsCustom) ||
    (project.target_words ?? null) !== (targetWords === "" ? null : Number(targetWords)) ||
    (project.prompt_template_id || "") !== promptTemplateId || (project.prompt_template_version ?? null) !== promptTemplateVersion);
  const ready = Boolean((scriptOrigin ? draft.value.editorBody.trim() : generatedOrigin?.body.trim() || source && chosenText?.text.trim()) &&
    (referenceLayout || validTargetSeconds(draft.value.targetSeconds)) && validTargetWords(targetWords, draft.value.targetWordsCustom) &&
    !activeRun && !pendingSourceAttachment && (!draft.value.editorDirty || referenceLayout || scriptOrigin));
  const current = creation?.current_draft;
  const visibleScript = current || draft.value.editorDirty ? draft.value.editorBody : generatedOrigin?.body || chosenText?.text || "";
  // The first stream event has no body while the agent is preparing. Only use
  // actual text from this run; keep the saved manuscript visible until then.
  const streamedBody = activeRun && rewriteUpdate?.id === run?.id && typeof rewriteUpdate?.preview_body === "string"
    ? rewriteUpdate.preview_body : null;
  const hasCandidate = !!run?.candidate_mode && (!!activeRun || run.candidate?.state === "ready");
  const candidateVisible = hasCandidate && (scriptView.runId !== run?.id || !scriptView.original);
  const review = Boolean(current);
  const editorOutdated = Boolean(creation && current &&
    (draft.value.editorCreationId !== creation.id || draft.value.editorBaseRevision !== current.number));
  const reviewMaterial = creation?.materials.find(item => item.source_text_id) || creation?.materials[0];
  const articleOrigin = scriptOrigin?.article;
  const articleTitle = articleOrigin ? scriptOrigin?.title : undefined;
  const reviewOriginName = articleOrigin ? "网页原文" : scriptOrigin ? scriptOrigin.kind === "user_text" ? "我的稿件" : "已有稿件" : generatedOrigin ? "已选用的候选文案" : reviewMaterial?.source_type ? textKindNames[reviewMaterial.source_type] : "来源文字";
  const reviewText = scriptOrigin?.body || (generatedOrigin ? generatedOrigin.body : reviewMaterial?.text || "原文不可用");
  function changeStep(step: "extract" | "rewrite") { change("workspaceStep", step); onStepChange?.(step); }
  const workflowBusy = Boolean(handoffBusy || busy || candidateControl.busy || candidateControl.pending || activeDownload || activeAsr || pendingSourceAttachment || activeRun);
  const workflowBlocked = authStopped || draft.status.state === "conflict" || draft.status.state === "error" || candidateControl.blocked || !!candidateControl.pending;
  const extractCanNext = Boolean((generatedOrigin?.body.trim() || source && (correctionDirty ? draft.value.manualText.trim() : viewedText?.text.trim() || chosenText?.text.trim())) &&
    !originalLocked && !workflowBusy && !workflowBlocked && !correctionElsewhere);
  const rewriteCanNext = Boolean(visibleScript.trim() && !editorOutdated &&
    !workflowBusy && !workflowBlocked);
  const canNext = extracting ? extractCanNext : rewriteCanNext;
  const savedDraftStatus = articleOrigin ? (draft.value.editorDirty ? "修改未保存" : "已保存讲解稿") : "下一步自动保存";
  const workflowStatus = extracting
    ? workflowBusy ? busy === "manual" ? "正在保存原文" : activeAsr ? transcriptionJob?.stage || "正在提取文案" : "正在获取素材" : correctionElsewhere ? "请核对原文来源" : correctionDirty || viewingUnchosen ? "下一步自动保存并选用" : chosenText || generatedOrigin ? "原文已选用" : transcript ? "已提取 · 未选用" : "未确认"
    : candidateControl.pending ? "正在核对文案操作" : activeRun ? "正在改写" : busy === "save-script" ? "正在保存正文" : editorOutdated ? "需核对版本" : visibleScript.trim() ? savedDraftStatus : "请填写正文";
  const workflowFailed = Boolean(error || extracting && (downloadJob?.status === "failed" || source?.transcription_status === "failed") || !extracting && run?.status === "failed");
  const artifactState: CopyWorkflowBridge["artifact"]["state"] = workflowBusy ? "running" : workflowFailed ? "failed" : workflowBlocked || !extracting && (editorOutdated || project.is_input_stale) ? "stale" : canNext ? "ready" : extracting ? chosenText || viewedText || correctionDirty ? "editing" : "empty" : current || draft.value.editorDirty ? "editing" : "empty";
  const artifactSummary = extracting ? correctionDirty ? draft.value.manualText : chosenText?.text || viewedText?.text || generatedOrigin?.body || "" : visibleScript;
  const bridgeCallback = useRef(onWorkflowChange);
  bridgeCallback.current = onWorkflowChange;
  const bridgeActions = useRef({ next: noWorkflowAction, previous: noWorkflowAction });
  bridgeActions.current = {
    next: () => {
      if (!canNext) return;
      if (extracting) void (async () => {
        if (correctionDirty && !await saveManualText()) return;
        if (!correctionDirty && viewingUnchosen && !await confirmText()) return;
        if (alive.current) changeStep("rewrite");
      })();
      else void continueWithScript();
    },
    previous: () => { if (workflowBusy) return; if ((generatedOrigin || scriptOrigin) && onBackToLearning) onBackToLearning(); else changeStep("extract"); },
  };
  const workflowNext = useCallback(() => bridgeActions.current.next(), []);
  const workflowPrevious = useCallback(() => bridgeActions.current.previous(), []);
  useEffect(() => {
    if (!referenceLayout) return;
    bridgeCallback.current?.({ projectId: project.id, articleTitle,
      step: extracting ? "extract" : "rewrite",
      artifact: { label: articleOrigin ? "讲解稿" : scriptOrigin ? "我的稿件" : extracting ? "当前文案" : "改写文案", state: artifactState, summary: artifactSummary.trim().slice(0, 180) },
      statusText: workflowStatus, canNext, busy: workflowBusy, next: workflowNext, previous: workflowPrevious,
      newTask: noNewTask, openHistory: noWorkflowAction });
  }, [referenceLayout, active, project.id, articleTitle, extracting, artifactState, artifactSummary, workflowStatus, canNext, workflowBusy, workflowNext, workflowPrevious]);
  return <>
    {!embedded && !referenceLayout && <StepBar reviewing={!extracting} />}
    {!referenceLayout && <div className="vc-project-line"><span>任务 {project.id.slice(0, 8)} · {time(project.updated_at)}</span><span>{extracting ? "01 / 提取文案" : "02 / 改写文案"}</span></div>}
    {error && <div className="alert error" role="alert">{error}</div>}
    {extracting && transcript && transcriptionJob?.status === "failed" && <div className="alert error" role="alert">{transcriptionJob.error?.message || "本次提取未完成，请重试。"} 当前显示的是此前保存的文案。</div>}
    {notice && <div className="alert notice" role="status">{notice}</div>}
    {candidateControl.pending && <div className="alert notice" role="status">上次文案操作尚未确认，当前正文已保留。<button type="button" className="secondary" disabled={candidateControl.busy} onClick={() => void candidateControl.recover()}>核对上次操作</button></div>}
    {candidateControl.error && <div className="alert error" role="alert">{candidateControl.error}<button type="button" className="secondary" onClick={candidateControl.reload}>重新读取文案操作</button></div>}
    {pollError && <div className="alert notice" role="status">{pollError} 已保留任务，连接恢复后会继续读取。<button type="button" className="text-button" onClick={() => setPollAttempt(value => value + 1)}>立即重试</button></div>}
    {pendingSourceAttachment && <div className="alert notice" role="status">新素材已保存，正在关联到此任务。关联完成前暂停原文确认、写稿和稿件保存；若关联失败，可在来源区域重新关联。</div>}
    {draft.status.state === "error" || draft.status.state === "conflict" ? <div className="alert error" role="alert">{draft.status.message}{draft.status.state === "conflict" && <button type="button" className="text-button" onClick={() => { if (!draft.value.manualText) draft.reload(); else setNotice("先复制校正中的文字，再放弃修改并重新读取。"); }}>重新读取草稿</button>}</div> : null}
    {run && (!referenceLayout || extracting || ["failed", "interrupted"].includes(run.status)) && <div className={`vc-task-status ${run.status}`} role="status" aria-live="polite"><div><strong>{runStatusNames[run.status]}</strong><span>{runStageNames[run.stage] || run.stage || "等待状态更新"}</span></div>{run.error && <p>{run.error.message}</p>}{activeRun && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void cancelRewrite()}>取消仿写</button>}</div>}
    {run && !activeRun && ["failed", "interrupted", "cancelled"].includes(run.status) && run.preview_body?.trim() && <section className="panel vc-card" aria-label="已保留的部分正文"><div className="vc-card-head"><h3>已保留的部分正文</h3><button type="button" className="secondary" disabled={workflowBusy || workflowBlocked || editorOutdated} onClick={() => void recoverPartialBody()}>恢复文字继续编辑</button></div><p>这段文字尚未完整生成，使用前请补全并核对。</p><textarea aria-label="已保留的正文" readOnly value={run.preview_body} /></section>}
    {scriptOrigin ? ManualReviewPanel() : extracting && generatedOrigin ? <section className="panel vc-generated-origin"><span className="vc-pane-kicker">已保存的候选来源</span><h2>{generatedOrigin.title}</h2><p>这份任务从学习对标选用文案后建立。可继续修改口播稿，或在上方新建提取任务。</p><button type="button" className="primary" onClick={() => changeStep("rewrite")}>继续改写这份文案 →</button></section> : extracting ? <div className="vc-extraction" data-testid="vc-extraction">
      <div className="vc-extract-grid">{SourcePanel()}{OriginalPanel()}</div>
      {!referenceLayout && <footer className="vc-extract-footer"><div><span className={`vc-status-dot ${chosenText && !correctionDirty && !viewingUnchosen ? "confirmed" : ""}`} /><strong>{correctionDirty ? "校正尚未保存" : viewingUnchosen ? "当前版本未选用" : chosenText ? "原文已选用" : transcript ? "文案已提取 · 未选用" : "原文未确认"}</strong><span>{chosenText && !correctionDirty && !viewingUnchosen ? `${textKindNames[chosenText.kind]} · 版本 ${chosenText.version} · ${chosenText.text.trim().length} 字` : "核对右侧原文后，选择用于下一步的版本"}</span></div><button type="button" className="primary" disabled={!chosenText || originalLocked || correctionDirty || correctionElsewhere || viewingUnchosen} onClick={() => changeStep("rewrite")}>下一步：改写文案 →</button></footer>}
    </div> : referenceLayout ? ReferenceRewritePanel() : <>
    <div className="vc-back-row"><button type="button" className="text-button" onClick={() => { if (generatedOrigin && onBackToLearning) onBackToLearning(); else changeStep("extract"); }}>{generatedOrigin ? "← 返回学习对标" : "← 返回提取文案"}</button><span>{generatedOrigin ? creation?.approved_revision === current?.number ? "候选原文已保留 · 当前口播稿已确认" : "候选原文已保留 · 口播稿待确认" : chosenText ? `${textKindNames[chosenText.kind]} · 版本 ${chosenText.version}` : "请先选择原文"}</span></div>
    {review ? <>
      <div className="vc-review-actions">
        <div><strong>02 改写文案 · 对照审稿</strong><small>{editorOutdated ? "本地编辑与当前稿件不一致" : creation?.status === "approved" && creation.approved_revision === current?.number ? `已确认第 ${current.number} 版` : `第 ${current?.number} 版 · 待确认`}</small></div>
        <div className="vc-row">
          <button type="button" className="secondary" onClick={() => setVersionOpen(true)}>版本历史</button>
          <button type="button" className="secondary" disabled={Boolean(busy) || Boolean(activeRun) || pendingSourceAttachment || !draft.value.editorDirty || editorOutdated} onClick={() => void saveDraft()}>保存修改</button>
          <button type="button" className="secondary" disabled={Boolean(busy) || Boolean(activeRun) || draft.value.editorDirty || !ready} onClick={() => void startRewrite()}>再生成一版</button>
          <button type="button" className="primary" disabled={Boolean(busy) || Boolean(activeRun) || pendingSourceAttachment || editorOutdated || project.is_input_stale || !draft.value.editorBody.trim() || !draft.value.editorTitle.trim() || !draft.value.editorDirty && creation?.approved_revision === current?.number} onClick={() => void approveDraft()}>{draft.value.editorDirty ? "保存并确认口播稿" : "确认口播稿"}</button>
        </div>
      </div>
      {project.is_input_stale && <div className="alert error" role="alert">本次输入已改变。当前旧稿仍按原始原文和业务资料展示；请按新输入再生成一版后确认。</div>}
      {editorOutdated && <div className="alert error vc-editor-conflict" role="alert">
        <span>{draft.value.editorCreationId !== creation?.id ? "业务输入已创建新的稿件任务，当前编辑仍来自旧任务。" : "当前稿件已有更新的版本。"}未保存内容保留在本机；请先复制需要的文字，再载入当前稿件。保存和确认已暂停。</span>
        <button type="button" className="secondary" onClick={() => void loadCurrentEditor()}>载入当前稿件</button>
      </div>}
      <div className="vc-review-grid">
        <section className="panel vc-card"><div className="vc-card-head"><div><span className="vc-index">来源</span><h2>{generatedOrigin ? "已选用的候选原文" : "参考原文"}</h2><p>{generatedOrigin ? "保留选用时的完整文案，右侧修改会另存版本" : "本次 WorkBuddy 读取的已选用文字版本"}</p></div><span className="vc-pill">{reviewOriginName}</span></div><div className="vc-card-body"><p className="vc-origin">{generatedOrigin?.title || reviewOriginName} · 版本 {generatedOrigin?.version ?? reviewMaterial?.source_text_version ?? "—"}</p><pre className="vc-readonly">{reviewText}</pre><div className="vc-meta-inline"><span>来源：{generatedOrigin ? `学习对标 · ${generatedOrigin.run_id.slice(0, 8)}` : reviewMaterial?.platform || "—"}</span><span>IP：{creation?.context_snapshot.profile ? `第 ${creation.context_snapshot.profile.version} 版` : "本次业务资料"}</span></div></div></section>
        <section className="panel vc-card">
          <div className="vc-card-head"><div><span className="vc-index">新稿</span><h2>我的口播稿</h2><p>编辑后保存新版本，再确认使用</p></div><span className={`vc-pill ${!editorOutdated && creation?.approved_revision === current?.number ? "success" : ""}`}>{editorOutdated ? "需核对编辑来源" : draft.value.editorDirty ? "有未保存修改" : creation?.approved_revision === current?.number ? "已确认" : "待确认"}</span></div>
          <div className="vc-card-body">
            <label className="vc-field"><span>标题</span><input value={draft.value.editorTitle} onChange={event => draft.update(previous => ({ ...previous, editorTitle: event.target.value, editorDirty: true }))} /></label>
            <label className="vc-field"><span>正文</span><textarea className="vc-editor-body" value={draft.value.editorBody} onChange={event => draft.update(previous => ({ ...previous, editorBody: event.target.value, editorDirty: true }))} /></label>
            <p className="vc-hint">修改另存为新版本；确认稿件不会开始制作或发布。</p>
            {!draft.value.editorDirty && !editorOutdated && !pendingSourceAttachment && !activeRun && !project.is_input_stale && creation?.approved_revision === current?.number && <div className="vc-handoff"><strong>口播稿已确认</strong><p>可将这版稿件送入已有数字人视频流程，视频制作仍由你单独启动。</p><button type="button" className="primary" onClick={() => onCreateVideo({ creation_id: creation!.id, revision: current!.number, script: current!.body, title: current!.title })}>去数字人视频</button></div>}
          </div>
        </section>
      </div>
      <details className="vc-reopen"><summary>查看改写设置</summary><div className={generatedOrigin ? "vc-generated-settings" : "vc-panels"}>{!generatedOrigin && OriginalPanel()}{SettingsPanel()}</div></details>
    </> : <div className="vc-panels">{!generatedOrigin && OriginalPanel()}{SettingsPanel()}</div>}
    </>}
    {!extracting && !referenceLayout && CandidatePanel()}
    {versionOpen && <div className="vc-drawer-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setVersionOpen(false); }}><aside className="vc-drawer" role="dialog" aria-modal="true" aria-labelledby="vc-version-heading"><div className="vc-drawer-heading"><h2 id="vc-version-heading">稿件版本</h2><button type="button" className="secondary" onClick={() => setVersionOpen(false)}>关闭</button></div>{creation?.revisions.map(item => <button key={item.number} type="button" className="vc-history-item" onClick={() => void loadRevision(item.number)}><strong>第 {item.number} 版 · {item.title}</strong><span>{item.actor === "agent" ? "WorkBuddy" : "我的修改"} · {time(item.created_at)}</span></button>)}{project.creation_ids.filter(id => id !== creation?.id).length > 0 && <div className="vc-prior-creations"><h3>以前的业务输入</h3>{project.creation_ids.filter(id => id !== creation?.id).map((id, index) => <button key={id} type="button" className="vc-history-item" onClick={() => void loadPreviousCreation(id)}><strong>旧稿任务 {index + 1}</strong><span>{id.slice(0, 8)} · 点击查看已保存稿件</span></button>)}</div>}{historyRevision && <div className="vc-version-detail"><h3>{historyRevision.title}</h3><pre>{historyRevision.body}</pre></div>}{previousCreation && <div className="vc-version-detail"><h3>{previousCreation.current_draft?.title || "该任务尚无稿件"}</h3><p className="vc-hint">创建于 {time(previousCreation.created_at)} · 保留了原任务使用的原文和 IP 资料</p><pre>{previousCreation.current_draft?.body || "未生成稿件"}</pre></div>}</aside></div>}
    {active && promptManagerOpen && <PromptTemplateManager onClose={() => setPromptManagerOpen(false)} onChanged={() => void reloadWritingTemplates()} onAuthError={onAuthError} />}
    {creation && current && <CopyReviewDialog open={active && copyReviewOpen} projectId={project.id} creation={creation} reviewId={draft.value.copyReviewId || ""}
      onReviewIdChange={id => { if (draft.value.copyReviewId !== id) change("copyReviewId", id); }}
      sourceChanged={draft.value.editorDirty || editorOutdated || Boolean(project.is_input_stale)}
      blocked={workflowBusy || workflowBlocked} onClose={() => setCopyReviewOpen(false)} onAuthError={onAuthError}
      onAdopted={async revision => { await refresh(true); onProjectChanged(); if (alive.current) setNotice(`优化文案已保存为第 ${revision} 版，请核对后确认新稿。`); }} />}
  </>;

  async function applyCandidate(action: "adopt" | "undo" | "discard") {
    if (!run || !creation || workflowBusy || workflowBlocked) return;
    if (action !== "discard" && draft.value.editorDirty && !await confirm({ title: action === "adopt" ? "采用候选文案？" : "恢复采用前的正文？", message: "当前未保存的编辑将被替换，请先复制需要保留的内容。", confirmLabel: action === "adopt" ? "采用候选" : "恢复原稿", cancelLabel: "继续编辑" })) return;
    if (!alive.current) return;
    await candidateControl.apply(run.id, action, project.version, creation.version);
  }
  function CandidatePanel() {
    const candidate = run?.candidate;
    if (!run?.candidate_mode || !candidate && !activeRun || candidate && !["ready", "adopted"].includes(candidate.state)) return null;
    const adopted = candidate?.state === "adopted";
    const expected = adopted ? candidate?.adopted_creation_version : candidate?.base_creation_version;
    const reason = candidate && (project.is_input_stale || creation?.version !== expected) ? "正文或来源已有变化，当前内容已保留。请复制需要的候选文字，再重新改写。" : "";
    return <ScriptCandidate targetWords={run.inputs?.target_words} title={candidate?.title} body={activeRun ? streamedBody || "" : candidate?.body || ""} busy={workflowBusy} pending={workflowBlocked} adopted={adopted} reason={reason}
      onAdopt={!adopted && !activeRun ? () => void applyCandidate("adopt") : undefined}
      onDiscard={!adopted && !activeRun ? () => void applyCandidate("discard") : undefined}
      onUndo={adopted && candidate?.base_revision ? () => void applyCandidate("undo") : undefined} />;
  }

  function ManualReviewPanel() {
    const locked = workflowBusy || workflowBlocked;
    return <section className="panel vc-card manual-script-review">
      <div className="vc-card-head"><div><h2>{articleOrigin ? "讲解稿" : "口播正文"}</h2>{scriptOrigin?.kind === "existing_creation" && <p>修改会保存为稿件的新版本。</p>}</div><span className="vc-pill">{articleOrigin ? workflowStatus : editorOutdated ? "需核对版本" : draft.value.editorDirty ? "修改未保存" : "下一步自动保存"}</span></div>
      <div className="vc-card-body">
        {editorOutdated && <div className="alert error" role="alert">稿件已有新版本；当前输入仍保留，保存和确认已暂停。<button type="button" className="text-button" onClick={() => void loadCurrentEditor()}>载入最新稿件</button></div>}
        <ScriptEditor label={articleOrigin ? "讲解稿正文" : "我的稿件正文"} className="vc-editor-body" rows={12} value={draft.value.editorBody} disabled={locked}
          onChange={value => draft.update(previous => ({ ...previous, editorBody: value, editorDirty: true }))} footer={<span>第 {current?.number || 1} 版</span>} />
        {visibleScript.trim().length > 0 && visibleScript.trim().length < 40 && <p className="vc-hint">稿件较短，将依据现有内容改写，请核对事实与表达。</p>}
        <div className="manual-script-review-actions">{articleOrigin && <button type="button" className="primary"
          disabled={locked || editorOutdated || !draft.value.editorDirty || !visibleScript.trim()}
          onClick={() => void persistVisibleScript(false)}>保存讲解稿</button>}<button type="button" className="secondary" disabled={locked || !ready || editorOutdated} onClick={() => void startRewrite()}>AI 改写</button>{activeRun && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void cancelRewrite()}>停止改写</button>}<button type="button" className="text-button" onClick={() => setAiOptionsOpen(value => !value)}>改写设置</button><button type="button" className="text-button" onClick={() => setVersionOpen(true)}>版本历史</button><details className="vc-optional-ai"><summary>AI 检查（可选）</summary><button type="button" className="secondary" disabled={locked || editorOutdated || !visibleScript.trim()} onClick={() => void reviewVisibleScript()}>检查当前正文</button></details>{!referenceLayout && <button type="button" className="primary" disabled={!rewriteCanNext} onClick={() => void continueWithScript()}>下一步：配音</button>}</div>
        {aiOptionsOpen && <section aria-label="AI 改写设置">{WritingControls(locked, false, false)}{RewriteExtraInputs(locked)}</section>}
        {activeRun && <RewriteProgress stage={rewriteUpdate?.stage || run?.stage} startedAt={run?.started_at} characters={streamedBody ? countCopyWords(streamedBody) : 0} notice={[rewriteSectionProgress(run?.meaning_plan?.length_sections), streamNotice].filter(Boolean).join(" · ")} />}
        {CandidatePanel()}
        <details className="vc-reopen"><summary>{articleOrigin ? "查看网页原文" : `查看初始稿件来源 · ${reviewOriginName}`}</summary>{articleOrigin ? <p style={{ overflowWrap: "anywhere" }}>{articleOrigin.url}</p> : <p>开始本次制作时保存的第 {scriptOrigin?.revision} 版，后续修改不会覆盖这份来源记录。</p>}<h3>{scriptOrigin?.title}</h3><pre className={articleOrigin ? "vc-readonly" : undefined}>{scriptOrigin?.body}</pre></details>
      </div>
    </section>;
  }

  function SourcePanel() {
    const failedDownload = downloadJob && ["failed", "cancelled", "interrupted"].includes(downloadJob.status);
    const downloadedUnattached = Boolean(downloadJob?.status === "succeeded" && downloadJob.video_source_id && downloadJob.video_source_id !== source?.id);
    const extractionRunning = Boolean(activeDownload || activeAsr || pendingSourceAttachment || busy === "download" || busy === "transcription" || busy === "import");
    const local = draft.value.sourceMode === "local";
    const audioSource = source?.media_type === "audio";
    const jobStatus = downloadJob?.platform === "local" ? ({ queued: "等待导入", running: "正在导入素材", succeeded: "素材已导入", failed: "导入失败", cancelled: "导入已取消", interrupted: "导入已中断" }[downloadJob.status]) : downloadJob ? downloadStatusNames[downloadJob.status] : "等待状态更新";
    const extractionDisabled = Boolean(busy) || extractionRunning || authStopped || draft.status.state === "conflict" || (local ? !localFile : !draft.value.sourceInput.trim());
    const extractionLabel = busy === "import" ? "正在上传素材…" : busy === "download" ? "正在提交…" : activeDownload || pendingSourceAttachment ? "正在获取素材…" : activeAsr || busy === "transcription" ? "正在提取文案…" : "提取文案";
    return <section className="panel vc-card vc-input-pane" aria-labelledby="vc-source-heading">
      <div className="vc-card-head"><div>{!referenceLayout && <span className="vc-pane-kicker">素材来源</span>}<h2 id="vc-source-heading">{referenceLayout ? "视频链接" : local ? "从本地音视频提取" : "从分享链接提取"}</h2></div>{!referenceLayout && <span className="vc-pill">{local ? "本地文件" : "抖音"}</span>}</div>
      <div className="vc-card-body">
        <AsrSetup active={active && !authStopped} onAuthError={onAuthError} onSettings={onOpenMediaSettings} onWorkDirectory={onWorkDirectory} onStatus={setAsrStatus} />
        {referenceLayout ? <div className="vc-reference-source-fields">
          <div className={`vc-reference-link ${!local ? "selected" : ""}`}><input id="vc-source-input" aria-label="视频链接或分享内容" maxLength={10000} value={draft.value.sourceInput} disabled={extractionRunning || authStopped} onFocus={() => { if (!extractionRunning) change("sourceMode", "link"); }} onChange={event => draft.update(previous => ({ ...previous, sourceInput: event.target.value, sourceMode: "link" }))} placeholder="请输入视频链接…" /><button type="button" disabled={extractionRunning || authStopped} onClick={() => void navigator.clipboard.readText().then(text => draft.update(previous => ({ ...previous, sourceInput: text, sourceMode: "link" }))).catch(() => setError("无法读取剪贴板，请在输入框中按 Ctrl + V 粘贴。"))}>粘贴</button>{draft.value.sourceInput && <button type="button" disabled={extractionRunning || authStopped} onClick={() => change("sourceInput", "")}>清空</button>}</div>
          <div className="vc-reference-or">或</div>
          <input ref={fileInput} type="file" accept={mediaExtensions} className="vc-hidden-file" aria-label="选择本地音视频文件" disabled={extractionRunning || authStopped} onChange={event => { chooseLocalFile(event.target.files?.[0] || null); event.target.value = ""; }} />
          <button type="button" className={`vc-reference-upload ${dropActive ? "dragging" : ""} ${local ? "selected" : ""}`} disabled={extractionRunning || authStopped} onClick={() => fileInput.current?.click()} onDragOver={event => { event.preventDefault(); if (!extractionRunning && !authStopped) setDropActive(true); }} onDragLeave={() => setDropActive(false)} onDrop={event => { event.preventDefault(); setDropActive(false); if (extractionRunning || authStopped) return; if (event.dataTransfer.files.length !== 1) { setError("每次请选择一份音频或视频文件。"); return; } chooseLocalFile(event.dataTransfer.files[0]); }}><img src={uploadIcon} alt="" /><span><strong>{localFile ? localFile.name : "从音频或视频中提取文案"}</strong><small>{localFile ? `${bytes(localFile.size)} · ${local ? "已选用本地文件" : "点击重新选用本地文件"}` : "点击上传或拖入音频 / 视频，提取其中的文案。"}</small></span></button>
          {local && !localFile && draft.value.importFileName && <p className="vc-reference-note">上次文件：{draft.value.importFileName}；继续上传需重新选择。</p>}
          <button type="button" className="primary vc-extract-button" disabled={extractionDisabled} onClick={() => local ? void startImport() : void startDownload()}>{extractionLabel}</button>
          <p className="vc-reference-note">支持抖音分享文本，本地音视频 ≤ 500 MB。提取后自动用 WorkBuddy 校对，仅发送文字，使用已配置的模型额度。</p>
          {busy === "import" && <div className="vc-import-progress" role="status"><span>正在上传并检查音视频…</span><button type="button" className="text-button" onClick={() => importController.current?.abort()}>取消上传</button></div>}
        </div> : <>
        <div className="vc-source-modes" role="group" aria-label="提取来源"><button type="button" className={!local ? "selected" : ""} aria-pressed={!local} disabled={extractionRunning} onClick={() => change("sourceMode", "link")}>链接提取</button><button type="button" className={local ? "selected" : ""} aria-pressed={local} disabled={extractionRunning} onClick={() => change("sourceMode", "local")}>本地音视频</button></div>
        {local ? <>
          <input ref={fileInput} type="file" accept={mediaExtensions} className="vc-hidden-file" aria-label="选择本地音视频文件" disabled={extractionRunning} onChange={event => { chooseLocalFile(event.target.files?.[0] || null); event.target.value = ""; }} />
          <div className={`vc-file-drop ${dropActive ? "dragging" : ""}`} onDragOver={event => { event.preventDefault(); if (!extractionRunning) setDropActive(true); }} onDragLeave={() => setDropActive(false)} onDrop={event => { event.preventDefault(); setDropActive(false); if (extractionRunning) return; if (event.dataTransfer.files.length !== 1) { setError("每次请选择一份音频或视频文件。"); return; } chooseLocalFile(event.dataTransfer.files[0]); }}>
            <strong>{localFile ? localFile.name : "把音频或视频拖到这里"}</strong><span>{localFile ? bytes(localFile.size) : "MP4 / MOV / WebM / MP3 / WAV / M4A / FLAC"}</span><button type="button" className="secondary" disabled={extractionRunning} onClick={() => fileInput.current?.click()}>{localFile ? "更换文件" : "选择文件"}</button><small>单个文件不超过 500 MB</small>
          </div>
          {!localFile && draft.value.importFileName && <p className="vc-hint vc-file-restore">上次选择：{draft.value.importFileName}。刷新后需重新选择文件；已完成的导入与转写仍保留。</p>}
        </> : <>
        <label className="vc-field" htmlFor="vc-source-input"><span>视频链接或分享内容</span><textarea id="vc-source-input" className="vc-share" maxLength={10000} value={draft.value.sourceInput} disabled={extractionRunning || authStopped} onChange={event => change("sourceInput", event.target.value)} placeholder="粘贴抖音分享内容，或 https://v.douyin.com/…" /><small>支持公开抖音作品，整段分享内容可直接粘贴。</small></label>
        <div className="vc-input-tools"><button type="button" className="text-button" disabled={extractionRunning} onClick={() => void navigator.clipboard.readText().then(text => change("sourceInput", text)).catch(() => setError("无法读取剪贴板，请在输入框中按 Ctrl + V 粘贴。"))}>粘贴</button><button type="button" className="text-button" disabled={extractionRunning || !draft.value.sourceInput} onClick={() => change("sourceInput", "")}>清空输入</button><span>{draft.value.sourceInput.length.toLocaleString()} / 10,000</span></div>
        </>}
        <div className="vc-extraction-progress" aria-label="提取进度" aria-live="polite">
          <div className={activeDownload || pendingSourceAttachment || busy === "import" ? "current" : source ? "done" : ""}><span>1</span><strong>{local ? "保存素材" : "获取视频"}</strong><small>{activeDownload || busy === "import" ? "处理中" : pendingSourceAttachment ? "正在关联" : source ? "已保存" : "等待输入"}</small></div>
          <div className={activeAsr ? "current" : transcript ? "done" : ""}><span>2</span><strong>提取语音</strong><small>{activeAsr ? transcriptionJob?.stage || "转写中" : transcript ? "已提取" : "等待素材"}</small></div>
          <div className={chosenText ? "done" : transcript ? "current" : ""}><span>3</span><strong>核对原文</strong><small>{chosenText ? "已选用" : transcript ? "待核对" : "等待文案"}</small></div>
        </div>
        </>}
        {(activeDownload || activeAsr || failedDownload || downloadedUnattached) && <div className="vc-extract-task" role="status">
          <strong>{activeDownload ? jobStatus : pendingSourceAttachment ? "素材已保存，正在关联" : downloadedUnattached ? "素材已保存，等待关联" : activeAsr ? "正在识别素材中的语音" : jobStatus}</strong>
          {activeDownload && <span>{downloadJob!.downloaded_bytes > 0 ? bytes(downloadJob!.downloaded_bytes) : "正在读取作品信息"}{downloadJob!.total_bytes ? ` / ${bytes(downloadJob!.total_bytes!)}` : ""}</span>}
          {activeAsr && <span>结果会保存在右侧，请稍候。</span>}
          {downloadJob?.error && failedDownload && <p className="vc-inline-error">{downloadJob.error.message}</p>}
          {failedDownload && Boolean(downloadJob?.diagnostics?.length) && <details className="vc-source-diagnostics"><summary>查看下载诊断与备用路径</summary><ol>{downloadJob!.diagnostics!.map((entry, index) => <li key={index}>
            {entry.provider === "playwright" ? "浏览器解析" : entry.provider === "yt-dlp" ? "备用下载器" : entry.stage === "public_page" ? "公开页面解析" : "视频下载"}
            {entry.attempt ? ` · 第 ${entry.attempt} 次` : ""}{entry.http_status ? ` · HTTP ${entry.http_status}` : ""}
            {entry.error_kind === "timeout" ? " · 连接超时" : entry.error_kind === "tls" ? " · 证书校验失败" : ""}
            {entry.result === "platform_verification_required" ? " · 平台要求登录或验证" : entry.result === "profile_busy" ? " · 专用浏览器仍被占用" : entry.result === "not_installed" ? " · 组件未安装" : entry.result === "resolved" ? " · 已取得匹配作品的媒体地址" : entry.result ? " · 本次未取得可用结果" : ""}
            {entry.retry ? " · 已安排自动重试" : ""}
          </li>)}</ol><p>诊断不包含浏览器 Cookie、账号密钥或视频签名地址。</p></details>}
          <div className="vc-row">{activeDownload && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void cancelDownload()}>取消提取</button>}{activeAsr && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void cancelTranscription()}>取消转写</button>}{failedDownload && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void retryDownload()}>重试提取</button>}{failedDownload && downloadJob?.platform === "douyin" && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void openSourceBrowser()}>专用浏览器验证</button>}{downloadedUnattached && <button type="button" className="secondary" disabled={Boolean(busy) || attaching.current} onClick={() => void attachDownloadedSource()}>{downloadJob?.platform === "local" ? "关联已导入素材" : "关联已下载视频"}</button>}</div>
        </div>}
        {source ? <details className="vc-reference-source-details" open={!referenceLayout || !transcript || asrStatus?.available === false ? true : undefined}><summary>来源预览与提取设置<span>{audioSource ? "本地音频" : source.platform === "local" ? "本地视频" : "抖音视频"} · {duration(source.media_info?.duration)}</span></summary><div className="vc-source-evidence">
          <div className="vc-section-head"><h3>{audioSource ? "参考音频" : "参考视频"}</h3>{source.platform !== "local" && source.source_url && <a href={source.source_url} target="_blank" rel="noreferrer">打开原作品 ↗</a>}</div>
          <div className={`vc-source-media${audioSource ? " vc-audio-source" : ""}`}><div className="vc-player-wrap">{source.asset_id && !videoFailed ? audioSource ? <AudioPreview controls preload="metadata" aria-label="参考音频预览" src={`/api/media/assets/${encodeURIComponent(source.asset_id)}/file`} onError={() => setVideoFailed(true)} /> : <MediaPreview controls preload="metadata" aria-label="参考视频预览" src={`/api/media/assets/${encodeURIComponent(source.asset_id)}/file`} onError={() => setVideoFailed(true)} /> : <div className="vc-video-unavailable">{source.file_cleanup_status === "removed" ? "本地文件已删除，文字仍保留。" : "素材暂时无法播放。"}{source.asset_id && <button type="button" className="text-button" onClick={() => setVideoFailed(false)}>重试播放</button>}</div>}</div><div className="vc-source-caption"><strong>{source.original_filename || source.author || (source.platform === "local" ? "本地导入素材" : source.platform === "xiaohongshu" ? "小红书公开作品" : "抖音公开作品")}</strong><span>时长 {duration(source.media_info?.duration)}</span><span>{source.media_info?.width ? `${source.media_info.width} × ${source.media_info.height}` : audioSource ? "音频已保存" : "素材已保存"}</span></div></div>
          {!activeAsr && !activeDownload && !pendingSourceAttachment && source.asset_id && !transcript && <div className="vc-resume-extraction"><p>{source.transcription_status === "failed" ? "转写未完成，素材已保留。" : source.transcription_status === "cancelled" ? "转写已取消，可继续提取。" : source.transcription_status === "interrupted" ? "上次转写已中断，可重新提取。" : "素材已保存，尚未得到语音原文。"}</p>{transcriptionJob?.error && <p className="vc-inline-error">{transcriptionJob.error.message}</p>}<button type="button" className="secondary" disabled={Boolean(busy) || asrStatus?.available === false} onClick={() => void startTranscription()}>继续提取文案</button></div>}
          <details className="vc-source-details"><summary>来源信息与文件管理</summary><p>{source.platform === "local" ? `原文件：${source.original_filename || "本地素材"}` : `作品 ID：${source.platform_video_id}`}</p>{source.asset_id && transcript && <button type="button" className="secondary" disabled={Boolean(busy) || activeAsr || pendingSourceAttachment || asrStatus?.available === false} onClick={() => void startTranscription()}>重新提取语音</button>}{source.file_cleanup_status === "available" && <button type="button" className="text-button" disabled={Boolean(busy) || activeAsr || pendingSourceAttachment} onClick={() => void deleteLocalVideo()}>{audioSource ? "删除本地音频" : "删除本地视频"}</button>}{source.file_cleanup_error && <p className="vc-inline-error">{source.file_cleanup_error}</p>}</details>
        </div></details> : !referenceLayout && <div className="vc-source-placeholder"><svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true"><rect x="4" y="5" width="24" height="22" rx="5" fill="none" stroke="currentColor" strokeWidth="1.5"/><path d="m13 11 8 5-8 5z" fill="none" stroke="currentColor" strokeWidth="1.5"/></svg><p>{local ? "音视频预览将在这里显示" : "参考视频将在这里显示"}</p><span>提取后可播放素材，边听边校对</span></div>}
        {referenceLayout && <PlatformShortcuts />}
      </div>
      {!referenceLayout && <div className="vc-source-submit">
        <button type="button" className="primary vc-extract-button" disabled={Boolean(busy) || extractionRunning || authStopped || draft.status.state === "conflict" || (local ? !localFile : !draft.value.sourceInput.trim())} onClick={() => local ? void startImport() : void startDownload()}>{busy === "import" ? "正在上传素材…" : busy === "download" ? "正在提交…" : activeDownload || pendingSourceAttachment ? "正在获取素材…" : activeAsr || busy === "transcription" ? "正在提取文案…" : "提取文案"}<span aria-hidden="true">↗</span></button>
        {busy === "import" && <div className="vc-import-progress" role="status"><span>正在接收并检查音视频，完成后自动提取语音。</span><button type="button" className="text-button" onClick={() => importController.current?.abort()}>取消上传</button></div>}
      </div>}
    </section>;
  }

  function OriginalPanel() {
    const editorValue = correctionDirty ? draft.value.manualText : viewedText?.text || "";
    const base = textItems.find(item => item.id === (correctionDirty ? draft.value.manualBaseTextId : viewedText?.base_text_id));
    return <section className="panel vc-card vc-original-pane" aria-labelledby="vc-original-heading">
      <div className="vc-card-head"><div>{!referenceLayout && <span className="vc-pane-kicker">提取结果</span>}<h2 id="vc-original-heading">原文案</h2></div>{(!referenceLayout || viewedText || correctionDirty) && <span className={`vc-pill ${chosenText && !correctionDirty && !viewingUnchosen ? "success" : ""}`}>{correctionDirty ? "校正未保存" : chosenText && !viewingUnchosen ? "已选用" : viewedText ? "待核对" : "等待提取"}</span>}</div>
      <div className="vc-original-body">
        {textItems.length > 0 && <div className="vc-original-toolbar"><label htmlFor="vc-original-version">当前版本</label><select id="vc-original-version" value={selectedTextId} disabled={correctionDirty || originalLocked} onChange={event => { setSelectedTextId(event.target.value); draft.update(previous => ({ ...previous, viewedSourceId: source?.id || "", viewedTextId: event.target.value })); }}>{textItems.map(item => <option key={item.id} value={item.id}>{textKindNames[item.kind]} · v{item.version}{project.text_id === item.id ? " · 已选用" : ""}</option>)}</select><button type="button" className="text-button" onClick={() => setTextVersionsOpen(value => !value)} aria-expanded={textVersionsOpen}>版本记录</button></div>}
        {textVersionsOpen && <div className="vc-original-versions">{textItems.map(item => <div key={item.id}><strong>{textKindNames[item.kind]} · v{item.version}</strong><span>{time(item.created_at)}{item.base_text_id ? ` · 基于版本 ${textItems.find(candidate => candidate.id === item.base_text_id)?.version || "—"}` : ""}</span></div>)}</div>}
        {correctionElsewhere && <div className="vc-orphan-draft" role="alert"><strong>另一来源的校正尚未保存</strong><p>当前任务的来源已改变。请先复制下面的旧校正，或放弃后编辑当前原文。</p><textarea readOnly aria-label="之前来源的未保存校正" value={draft.value.manualText} /><button type="button" className="secondary" onClick={() => void discardCorrection()}>放弃旧校正</button></div>}
        {source && (viewedText || correctionDirty || !activeAsr) ? <>
          <div className="vc-original-label"><label htmlFor="vc-manual-text">{correctionDirty ? "校正文案" : viewedText ? textKindNames[viewedText.kind] : "手动补充原文"}</label><span>{editorValue.trim().length.toLocaleString()} 字</span></div>
          {viewedText?.proofreading_warning && <p className="vc-hint" role="status">{viewedText.proofreading_warning}</p>}
          {Boolean(viewedText?.uncertain_terms?.length) && <p className="vc-inline-error" role="status">以下词语仍需对照原声核对：{viewedText!.uncertain_terms!.join("、")}</p>}
          <textarea id="vc-manual-text" className="vc-original-editor" spellCheck={false} value={editorValue} disabled={originalLocked || correctionElsewhere} onChange={event => draft.update(previous => ({ ...previous, manualText: event.target.value, manualDirty: true, manualSourceId: source.id, manualBaseTextId: correctionDirty ? previous.manualBaseTextId : viewedText?.id || "", manualRequestId: "" }))} placeholder="核对音视频后，可在这里补充原文。" />
          <div className="vc-original-note"><span>{viewedText?.kind === "post_caption" && !correctionDirty ? "这是作品发布文案，请对照视频核实；语音转写会单独保存。" : correctionDirty ? `校正会保存为新版本${base ? `，基于${textKindNames[base.kind]} v${base.version}` : ""}，下一步自动保存并选用。` : referenceLayout ? "可直接校正错字，下一步自动保存并选用；原始版本会保留。" : "可直接在上方校正错字，原始版本会保留。"}</span></div>
          <div className="vc-original-actions">{correctionDirty ? <><button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void discardCorrection()}>放弃修改</button>{!referenceLayout && <button type="button" className="primary" disabled={originalLocked || !draft.value.manualText.trim()} onClick={() => void saveManualText()}>{busy === "manual" ? "正在保存…" : "保存并选用校正版"}</button>}</> : viewedText && <><button type="button" className="secondary" onClick={() => void navigator.clipboard.writeText(viewedText.text).then(() => setNotice("原文已复制。")).catch(() => setError("复制失败，请选中文字后按 Ctrl + C。"))}>复制原文</button>{!referenceLayout && <button type="button" className="primary" disabled={originalLocked || project.text_id === viewedText.id} onClick={() => void confirmText()}>{project.text_id === viewedText.id ? "已选用这份原文" : "选用这份原文"}</button>}</>}</div>
        </> : referenceLayout ? <textarea className="vc-original-editor" aria-label="提取的原文案" readOnly placeholder={activeAsr ? "正在提取语音，完成后可在这里校对…" : activeDownload || pendingSourceAttachment ? "正在获取参考素材…" : "提取的文案会显示在这里…"} /> : <div className="vc-original-empty" role="status"><svg viewBox="0 0 48 48" width="48" height="48" aria-hidden="true"><path d="M13 6h15l8 8v27H13zM28 6v9h8M19 23h11M19 29h11M19 35h7" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinejoin="round"/></svg><h3>{activeAsr ? "正在提取语音" : activeDownload || pendingSourceAttachment ? "正在获取参考素材" : "原文案将在这里出现"}</h3><p>{activeAsr ? "完成后可直接校对、保存，再进入改写。" : draft.value.sourceMode === "local" ? "在左侧选择音视频，点击「提取文案」。" : "在左侧粘贴分享内容，点击「提取文案」。"}</p></div>}
      </div>
    </section>;
  }

  async function attachDownloadedSource() {
    if (!downloadJob?.video_source_id || busy || attaching.current) return;
    setBusy("attach"); setError("");
    try {
      await saveInputs({ source_id: downloadJob.video_source_id, text_id: null });
      draft.update(previous => ({ ...previous, extractionSourceId: downloadJob.video_source_id || "", extractionIntent: "transcribe", transcriptionJobId: "", transcriptionRequestId: "", transcriptionSourceId: downloadJob.video_source_id || "" }));
    } catch (failure) { fail(failure); }
    finally { if (alive.current) setBusy(""); }
  }

  async function discardCorrection() {
    const accepted = await confirm({ title: "放弃未保存的校正？", message: "这段校正尚未保存为文字版本。", confirmLabel: "放弃校正", cancelLabel: "继续编辑", tone: "danger" });
    if (accepted && alive.current) draft.update(previous => ({ ...previous, manualText: "", manualDirty: false, manualRequestId: "", manualBaseTextId: "", manualSourceId: source?.id || "" }));
  }

  function WritingControls(locked: boolean, showRewrite = true, showCheck = true) {
    const templateKey = promptTemplateId ? `${promptTemplateId}@${promptTemplateVersion ?? ""}` : "";
    const hasExactTemplate = writingTemplates.some(item => `${item.id}@${item.version}` === templateKey);
    const snapshot = project.prompt_template_snapshot;
    const selectedName = snapshot?.id === promptTemplateId && snapshot.version === promptTemplateVersion ? snapshot.name : writingTemplates.find(item => item.id === promptTemplateId)?.name || "已保存模板";
    const wordMode = targetWords === "" && !draft.value.targetWordsCustom ? "original" : "custom";
    return <>
      <div className={`vc-reference-config-row vc-writing-controls${showRewrite ? "" : " vc-writing-controls-compact"}`}>
        <RewriteModeControl mode={draft.value.rewriteMode || "preserve"} disabled={locked} profileState={profileState} onEditProfile={onOpenProfile} onChange={value => { change("rewriteMode", value); saveRewritePreference(userId, value); }} />
        <label className="vc-field"><span>改写模型</span><select value={draft.value.rewriteModelPolicy || "configured"} disabled={locked} onChange={event => change("rewriteModelPolicy", event.target.value as "fast" | "configured")}><option value="configured">沿用模板或设置中的模型</option><option value="fast">GLM 5.3 Flash</option></select></label>
        <div className="vc-field vc-prompt-field"><div className="vc-writing-label"><label htmlFor="vc-writing-template">写作提示词</label><button type="button" className="text-button" onClick={() => setPromptManagerOpen(true)}>管理</button></div><select id="vc-writing-template" value={templateKey} disabled={locked || templatesLoading} onChange={event => {
          const selected = writingTemplates.find(item => `${item.id}@${item.version}` === event.target.value);
          draft.update(previous => ({ ...previous, promptTemplateId: selected?.id || "", promptTemplateVersion: selected?.version ?? null, rewriteModelPolicy: undefined, rewriteRequestId: "" }));
        }}><option value="">默认表达风格</option>{templateKey && !hasExactTemplate && <option value={templateKey} disabled>{selectedName} · 原任务版本 v{promptTemplateVersion ?? "—"}</option>}{writingTemplates.map(item => <option key={`${item.id}@${item.version}`} value={`${item.id}@${item.version}`}>{item.name} · v{item.version}</option>)}</select></div>
        <div className="vc-field vc-writing-length"><label htmlFor="vc-writing-words">改写篇幅</label><select id="vc-writing-words" value={wordMode} disabled={locked} onChange={event => {
          const value = event.target.value;
          draft.update(previous => ({ ...previous, targetWords: value === "original" ? "" : targetWords || String(Math.max(1, countCopyWords(scriptOrigin ? draft.value.editorBody : generatedOrigin?.body || chosenText?.text || ""))), targetWordsCustom: value === "custom", rewriteRequestId: "" }));
        }}><option value="original">参考原文 · {countCopyWords(scriptOrigin ? draft.value.editorBody : generatedOrigin?.body || chosenText?.text || "")} 字</option><option value="custom">自定义字数</option></select>{wordMode === "custom" && <input aria-label="自定义目标字数" type="number" inputMode="numeric" min="1" step="1" value={targetWords} disabled={locked} onChange={event => change("targetWords", event.target.value)} placeholder="目标字数" />}</div>
        {showRewrite && <button type="button" className="primary" disabled={locked || !ready} onClick={() => void startRewrite()}>{busy === "rewrite" || activeRun ? "正在改写…" : "AI 改写"}</button>}
        {showCheck && <button type="button" className="vc-ai-review-button" disabled={locked || editorOutdated || !visibleScript.trim()} onClick={() => void reviewVisibleScript()}>检查当前正文</button>}
      </div>

      <p className="vc-writing-length-help">填写字数后优先按目标篇幅改写，保留核心意思和事实；不保证逐字相等。</p>
      {templateReadError && <div className="vc-writing-inline-error" role="alert">提示词读取失败：{templateReadError}<button type="button" className="text-button" onClick={() => void reloadWritingTemplates()}>重新读取</button></div>}
      {!validTargetWords(targetWords, draft.value.targetWordsCustom) && <p className="vc-inline-error">参考字数需为正整数。</p>}

    </>;
  }

  function RewriteExtraInputs(locked: boolean) {
    const selectedMode = draft.value.rewriteMode || "preserve";
    return <details className="vc-reference-business"><summary>补充改写要求</summary>
      <div className="vc-reference-business-grid"><label className="vc-field"><span>表达偏好</span><input value={draft.value.style} disabled={locked} onChange={event => change("style", event.target.value)} placeholder="例如：讲得直接一些，少用专业术语" /></label></div>
      {selectedMode !== "preserve" && <div className="vc-reference-business-grid"><label className="vc-field"><span>目标受众</span><input value={draft.value.audience} disabled={locked} onChange={event => change("audience", event.target.value)} placeholder="留空沿用人设中的受众" /></label></div>}
      {selectedMode === "business" && <div className="vc-reference-business-grid"><label className="vc-field"><span>本次产品或业务（可选）</span><input value={draft.value.product} disabled={locked} onChange={event => change("product", event.target.value)} placeholder="要介绍的产品或服务" /></label><label className="vc-field vc-reference-selling"><span>独特卖点 / 可核实事实（可选）</span><textarea value={draft.value.sellingPoints} disabled={locked} onChange={event => change("sellingPoints", event.target.value)} placeholder="填写真实卖点、案例与必须保留的事实" /></label></div>}
    </details>;
  }

  function ReferenceRewritePanel() {
    const locked = workflowBusy || workflowBlocked || pendingSourceAttachment;
    return <div className="vc-reference-rewrite">
      {aiOptionsOpen && <section className="vc-reference-config vc-optional-ai" aria-label="AI 改写设置"><div className="vc-rewrite-config-heading"><h3>改写设置</h3><span>仅在点击魔法棒时使用</span></div>
        {WritingControls(locked, false, false)}
        {RewriteExtraInputs(locked)}
        {!generatedOrigin && chosenText && chosenText.text.trim().length < 40 && <p className="vc-inline-error">原文较短，将依据现有内容改写，请核对事实与表达。</p>}
      </section>}
      {project.is_input_stale && <div className="alert notice" role="status">来源资料已更新，右侧稿件仍保留。可直接修改，下一步将采用当前正文。</div>}
      {editorOutdated && <div className="alert error vc-editor-conflict" role="alert"><span>当前编辑来自旧版本。请先复制需要保留的内容，再载入最新稿件。</span><button type="button" className="secondary" onClick={() => void loadCurrentEditor()}>载入当前稿件</button></div>}
      <div className="vc-reference-review-grid">
        <section className="panel vc-card vc-reference-original"><div className="vc-card-head"><h2>原文案</h2>{(chosenText || generatedOrigin || reviewMaterial) && <span className="vc-reference-version">{generatedOrigin ? "候选原文" : reviewMaterial?.source_type ? textKindNames[reviewMaterial.source_type] : chosenText ? textKindNames[chosenText.kind] : "来源文字"} · v{generatedOrigin?.version ?? reviewMaterial?.source_text_version ?? chosenText?.version ?? "—"}</span>}</div><div className="vc-card-body"><textarea readOnly aria-label="改写所用原文案" className="vc-reference-script" value={generatedOrigin?.body || chosenText?.text || reviewText} placeholder="请先提取并选用原文案…" /></div></section>
        <section className="panel vc-card vc-reference-edited"><div className="vc-card-head"><div className="vc-editor-tools"><h2>口播正文</h2><div role="group" aria-label="口播正文工具">
          {activeRun ? <RewriteAction icon="stop" label="停止改写" hint="停止本次改写，保留原稿" disabled={Boolean(busy)} onClick={() => void cancelRewrite()} /> : <RewriteAction icon="wand" label={draft.value.rewriteMode === "business" ? "业务改编" : "AI 改写"} hint={draft.value.rewriteMode === "business" ? "按本次业务要求改编原文，原稿保留" : "保留原文主题和观点，优化口播表达，原稿保留"} disabled={locked || !ready} onClick={() => void startRewrite()} />}
          <RewriteAction icon="check" label="检查正文" hint="检查当前正文，查看修改建议" disabled={locked || editorOutdated || !visibleScript.trim()} onClick={() => void reviewVisibleScript()} />
          <RewriteAction icon="settings" label="改写设置" hint="调整改写风格、字数和补充要求" pressed={aiOptionsOpen} onClick={() => setAiOptionsOpen(value => !value)} />
        </div></div>{current && <button type="button" className="text-button" onClick={() => setVersionOpen(true)}>版本历史</button>}</div><div className="vc-card-body">
          {(activeRun || busy === "rewrite") && <RewriteProgress key={busy === "rewrite" ? "preparing" : run?.id} stage={busy === "rewrite" ? "starting" : rewriteUpdate?.stage || run?.stage} startedAt={busy === "rewrite" ? undefined : run?.started_at} characters={streamedBody ? countCopyWords(streamedBody) : 0} notice={[rewriteSectionProgress(run?.meaning_plan?.length_sections), streamNotice].filter(Boolean).join(" · ")} />}
          {hasCandidate && <div className="generation-script-tabs" role="group" aria-label="文案视图"><button type="button" aria-pressed={!candidateVisible} onClick={() => setScriptView({ runId: run!.id, original: true })}>当前正文</button><button type="button" aria-pressed={candidateVisible} onClick={() => setScriptView({ runId: run!.id, original: false })}>AI 候选</button></div>}
          <div hidden={candidateVisible}><ScriptEditor label="口播正文" className="vc-reference-script" value={run?.candidate_mode ? visibleScript : streamedBody ?? visibleScript} readOnly={Boolean(activeRun)} disabled={locked && !activeRun} onChange={value => draft.update(previous => ({ ...previous, editorBody: value, editorDirty: true }))} placeholder="直接填写要说的话，或使用 AI 改写。" /></div>
          {(candidateVisible || run?.candidate?.state === "adopted") && CandidatePanel()}
        </div></section>
      </div>
    </div>;
  }

  function SettingsPanel() {
    return <section className="panel vc-card"><div className="vc-card-head"><div><span className="vc-index">02</span><h2>改写设置</h2><p>用自己的业务事实写稿，不改动正式 IP 档案</p></div><span className={`vc-pill ${chosenText || generatedOrigin ? "" : "warning"}`}>{generatedOrigin ? "候选原文已选用" : chosenText ? "原文已选用" : "等待原文"}</span></div><div className="vc-card-body">
      <div className="vc-ip-card"><div><strong>本次采用的 IP</strong><p>{profile ? `${profile.fields.display_name || "已确认 IP"} · 第 ${profile.version} 版` : "暂无已确认 IP，本次将依据填写的业务资料改写。"}</p></div><span className="vc-pill">{profile ? `v${profile.version}` : "本次资料"}</span></div>
      {WritingControls(workflowBusy || workflowBlocked, false)}
      <div className="vc-form-grid"><label className="vc-field"><span>本次产品或业务（可选）</span><input value={draft.value.product} onChange={event => change("product", event.target.value)} placeholder="要介绍的产品或服务" /></label><label className="vc-field"><span>目标时长（秒）</span><input type="number" min="15" max="600" value={draft.value.targetSeconds} onChange={event => change("targetSeconds", event.target.value)} /></label></div>
      <label className="vc-field"><span>独特卖点 / 可核实事实（可选）</span><textarea value={draft.value.sellingPoints} onChange={event => change("sellingPoints", event.target.value)} placeholder="写下真实卖点、案例和必须保留的事实；未知数据请不要猜测。" /></label>
      <div className="vc-form-grid"><label className="vc-field"><span>目标受众补充</span><input value={draft.value.audience} onChange={event => change("audience", event.target.value)} placeholder="这条视频主要讲给谁听" /></label><label className="vc-field"><span>表达偏好</span><select value={draft.value.style} onChange={event => change("style", event.target.value)}>{draft.value.style && !["清晰解释", "直接有力", "温和叙述"].includes(draft.value.style) && <option value={draft.value.style}>{draft.value.style}</option>}<option value="">沿用 IP 表达风格</option><option value="清晰解释">清晰解释</option><option value="直接有力">直接有力</option><option value="温和叙述">温和叙述</option></select></label></div>
      <div className={`vc-form-status ${ready ? "ready" : ""}`} role="status">{!generatedOrigin && !source ? "先获取素材并核对原文。" : pendingSourceAttachment ? "新素材正在关联，完成后请重新选择原文。" : !generatedOrigin && !chosenText ? "请选择并确认一份原文。" : !validTargetSeconds(draft.value.targetSeconds) ? "目标时长需为 15–600 秒。" : draft.value.editorDirty ? "先保存当前稿件修改，再生成新版本。" : activeRun ? "WorkBuddy 正在处理本次稿件。" : "已具备写稿材料，可以生成或再生成一版。"}</div>
      <div className="vc-form-actions"><p>选定文字、本次要求和 IP 资料可能发送给 WorkBuddy 配置的模型；原始音视频文件留在本机。</p><div className="vc-row">{settingsChanged && <button type="button" className="secondary" disabled={Boolean(busy) || pendingSourceAttachment} onClick={() => void saveSettings()}>保存本次要求</button>}<button type="button" className="primary" disabled={Boolean(busy) || !ready} onClick={() => void startRewrite()}>{busy === "rewrite" ? "正在启动…" : profile ? review ? "再生成一版" : "一键仿写" : review ? "再生成通用稿" : "生成通用改写稿"}</button></div></div>
    </div></section>;
  }
}
