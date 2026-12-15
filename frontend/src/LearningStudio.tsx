import { workflowSources, type StepSourceKind } from "./workflow-source-choices";
import ArticleSourcePicker from "./ArticleSourcePicker";
import SavedScriptSource from "./SavedScriptSource";
import VideoAspectChoice from "./VideoAspectChoice";
import type { VideoAspect } from "./video-aspect";
import RawModelOutput from "./RawModelOutput";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api, ApiError, type MediaIntent, type MediaJob, type VideoCopyProjectDetail, type VideoCopyProjectSummary, type VideoSourceText } from "./api";
import type { PublishInitialMetadata } from "./PublishStudio";
import VideoCopyStudio, { type VideoCopyIntent } from "./VideoCopyStudio";
import ManualScriptStart, { type ManualScriptState } from "./ManualScriptStart";
import { useLocalDraft } from "./localDraft";
import { useConfirmDialog } from "./ConfirmDialog";
import { ReferenceWorkflowShell, type ReferenceArtifact, type ReferenceEntry, type ReferenceStep } from "./reference-clone";
import type { CopyWorkflowBridge } from "./reference-clone/workflow-bridge";
import { learningApi, type LearningBrain, type LearningCandidate, type LearningInputs, type LearningRun,
  type LearningRunEvent, type LearningRunInput, type LearningSample, type LearningSampleInput, type LearningTemplate,
  streamLearningRunEvents } from "./learning-api";
import WorkBuddyRecovery from "./WorkBuddyRecovery";
import "./learning-studio.css";
import { countCopyWords } from "./writing-api";
import "./reference-learning.css";
import ProductionStudio from "./ProductionStudio";
import type { WorkflowLocation, TaskTarget } from "./task-records";
import WorkflowAutomationSetup from "./WorkflowAutomationEntry";
import WorkflowWorkspace from "./WorkflowWorkspace";
import TaskNumber from "./TaskNumber";
import { workflowStatus } from "./workflow-execution-api";
import { workflowTaskIdentity, type WorkflowTaskIdentity, type WorkflowArrangement, type WorkflowNotice } from "./workflow-navigation";
import WorkflowExecutionProgress, { useWorkflowExecution } from "./WorkflowExecutionProgress";
import AsrSetup from "./AsrSetup";
import type { ProductionState, ProductionStep } from "./production-api";

type Tab = "extract" | "topics" | "marketing" | "brain";
type Props = {
  onNavigateTask?: (target: TaskTarget) => void;
  onOpenWorkflowContent?: (number: string) => void;
  active: boolean; userId: string; onAuthError: (error: unknown) => void;
  onCreateVideo: (intent: Omit<MediaIntent, "token">) => void; onOpenMediaSettings: () => void; onOpenConnection: () => void;
  onWorkDirectory?: () => void;
  onOpenProfile?: () => void;
  onPublishVideo?: (job: MediaJob, metadata: PublishInitialMetadata) => void;
  referenceLayout?: boolean; onEntryChange?: (entry: ReferenceEntry) => void;
  userLabel?: string; onLogout?: () => void;
  overviewRequest?: number; sharedChrome?: boolean; onBack?: () => void;
  historyRequest?: { token: string; kind: "tasks" | "generations"; runId?: string } | null;
  projectIntent?: ({ token: string; projectId: string } & WorkflowLocation) | null;
  onProjectIntentHandled?: (token: string) => void;
};

type CopyWorkflowMeta = Pick<CopyWorkflowBridge, "projectId" | "articleTitle" | "step" | "artifact" | "statusText" | "canNext" | "busy">;
function bindAspectToProject(draft: FormDraft, project: string, from: string) {
  const choices = {...draft.projectAspects};
  const aspect = choices[from];
  delete choices["new-draft"];
  if (aspect && !choices[project]) choices[project] = aspect;
  return choices;
}
type FormDraft = {
  tab: Tab; industry: string; personaDirection: string; persona: string; audience: string;
  workspaceStage?: "learning" | "rewrite"; copyAvailable?: boolean;
  startMode?: StepSourceKind;
  workflowStep?: ReferenceStep; productionProjectId?: string; projectAspects?: Record<string, VideoAspect>;
  product: string; marketingAudience: string; sellingPoints: string; marketingPersona: string; offer: string;
  templateId: string; targetWords: number; selectedRuns: Partial<Record<Tab, string>>;
  brainId: string; brainVersion: number; brainName: string; homepage: string; mode: "shallow" | "deep";
  brainSavedName?: string; brainNameSource?: LearningBrain["name_source"]; brainNameHomepage?: string;
  samples: LearningSampleInput[]; sampleLinks: string; sampleTitle: string; sampleText: string; sampleUrl: string;
  sampleSpokenComplete?: boolean;
  pending?: { payload: string; requestId: string }; brainPending?: { payload: string; requestId: string };
  adoptionRequests: Record<string, string>;
};
const initialForm = (): FormDraft => ({ tab: "extract", industry: "", personaDirection: "通用个人 IP", persona: "", audience: "",
  product: "", marketingAudience: "", sellingPoints: "", marketingPersona: "", offer: "", templateId: "general", targetWords: 300,
  selectedRuns: {}, brainId: "", brainVersion: 0, brainName: "", homepage: "", mode: "shallow", samples: [], sampleLinks: "",
  sampleTitle: "", sampleText: "", sampleUrl: "", sampleSpokenComplete: false, adoptionRequests: {} });
function validForm(value: unknown): value is FormDraft {
  if (!value || typeof value !== "object") return false;
  const v = value as FormDraft;
  return ["extract", "topics", "marketing", "brain"].includes(v.tab) &&
    ["industry", "personaDirection", "persona", "audience", "product", "marketingAudience", "sellingPoints", "marketingPersona", "offer", "templateId", "brainId", "brainName", "homepage", "sampleLinks", "sampleTitle", "sampleText", "sampleUrl"].every(k => typeof v[k as keyof FormDraft] === "string") &&
    [200, 300, 500, 800].includes(v.targetWords) && typeof v.brainVersion === "number" && ["shallow", "deep"].includes(v.mode) &&
    (v.workspaceStage === undefined || ["learning", "rewrite"].includes(v.workspaceStage)) &&
    (v.startMode === undefined || workflowSources.some(source => source.manual === v.startMode)) &&
    (v.workflowStep === undefined || [1,2,3,4,5,6,7].includes(v.workflowStep)) &&
    (v.projectAspects === undefined || (v.projectAspects !== null && typeof v.projectAspects === "object" && !Array.isArray(v.projectAspects) && Object.values(v.projectAspects).every(a => a === "portrait" || a === "landscape"))) &&
    (v.productionProjectId === undefined || typeof v.productionProjectId === "string") &&
    (v.copyAvailable === undefined || typeof v.copyAvailable === "boolean") &&
    (v.sampleSpokenComplete === undefined || typeof v.sampleSpokenComplete === "boolean") &&
    (v.brainSavedName === undefined || typeof v.brainSavedName === "string") &&
    (v.brainNameHomepage === undefined || typeof v.brainNameHomepage === "string") &&
    (v.brainNameSource === undefined || ["manual", "profile", "sample", "pending"].includes(v.brainNameSource)) &&
    Array.isArray(v.samples) && v.samples.every(sample => sample && typeof sample === "object" &&
      (sample.kind === "link" ? typeof sample.url === "string" : sample.kind === "video_text" ? typeof sample.source_id === "string" && typeof sample.text_id === "string" : sample.kind === "user_text" && [sample.title, sample.text, sample.url].every(item => typeof item === "string") && (sample.spoken_complete === undefined || typeof sample.spoken_complete === "boolean"))) &&
    Boolean(v.selectedRuns && typeof v.selectedRuns === "object" && Object.values(v.selectedRuns).every(id => typeof id === "string")) &&
    Boolean(v.adoptionRequests && typeof v.adoptionRequests === "object" && Object.values(v.adoptionRequests).every(id => typeof id === "string"));
}
const tabNames: Record<Tab, string> = { extract: "提取文案", topics: "爆款选题", marketing: "营销文案", brain: "IP 大脑" };
const statusNames: Record<LearningRun["status"], string> = { queued: "等待开始", running: "正在生成", awaiting_workbuddy: "等待 WorkBuddy 保存结果", completed: "已完成", incomplete: "未完成 · 已保留部分分析", failed: "生成失败", cancelled: "已取消", interrupted: "已中断" };
const kindNames = { topics: "选题", marketing: "营销文案", brain: "账号学习", scripts: "候选文案" };
const running = (run?: LearningRun | null) => Boolean(run && ["queued", "running"].includes(run.status));
const waitingWorkBuddy = (run?: LearningRun | null) => run?.status === "awaiting_workbuddy";
const errorText = (value: unknown) => value instanceof Error ? value.message : "操作未完成，请重试。";
const formatTime = (value: string) => new Date(value).toLocaleString("zh-CN", { hour12: false });
const activityTools: Record<string, string> = {
  learning_context_get: "读取任务资料", learning_sources_discover: "查找账号作品", learning_sample_read: "读取账号样本", learning_result_submit: "保存生成结果",
  ToolSearch: "查找工作台工具", DeferExecuteTool: "调用工作台工具", WebSearch: "搜索公开资料", WebFetch: "读取公开页面",
};
function activityText(event: LearningRunEvent) {
  const tool = activityTools[event.tool || ""] || "工作台工具";
  switch (event.code) {
    case "queued": return "任务已排队";
    case "starting": return "正在启动 WorkBuddy";
    case "reading_context": return "正在连接工作台并读取任务资料";
    case "generating": return "任务资料已读取，正在生成内容";
    case "mcp_ready": return "工作台连接已就绪";
    case "mcp_pending": return "正在等待工作台连接";
    case "tool_started": return `正在${tool}`;
    case "tool_ok": return `${tool}已完成`;
    case "tool_pending": return "作品仍在后台读取，正在等待下载或语音转写";
    case "tool_error": return `${tool}未完成`;
    case "schema_validation": return "结果格式需调整，WorkBuddy 正在重试";
    case "completed": return "分析已完成，结果已保存";
    case "incomplete": return "分析未完成，已保留部分结果和样本";
    case "failed": return "生成失败，请查看下方原因";
    case "cancelled": return "任务已取消";
    case "interrupted": return "任务已中断";
  }
}
function mergeActivity(first?: LearningRunEvent[], second?: LearningRunEvent[]) {
  const items = new Map<number, LearningRunEvent>();
  for (const event of [...(first || []), ...(second || [])]) items.set(event.seq, event);
  return [...items.values()].sort((a, b) => a.seq - b.seq).slice(-200);
}
function ActivityLog({ events, live, visible = true, notice }: { events: LearningRunEvent[]; live: boolean; visible?: boolean; notice?: string }) {
  const list = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const wasVisible = useRef(false);
  useEffect(() => {
    const justOpened = visible && !wasVisible.current;
    wasVisible.current = visible;
    if (!live || !visible) return;
    const frame = requestAnimationFrame(() => {
      if (list.current && (justOpened || follow.current)) list.current.scrollTop = list.current.scrollHeight;
    });
    return () => cancelAnimationFrame(frame);
  }, [events.at(-1)?.seq, live, visible]);
  return <div className="lh-activity">
    <div className="lh-activity-heading"><strong>WorkBuddy 处理进度</strong><span>{live ? "实时更新" : `${events.length} 条记录`}</span></div>
    <div ref={list} className="lh-activity-list" role="log" aria-live={live ? "polite" : "off"} aria-label="WorkBuddy 执行过程"
      onScroll={event => { const node = event.currentTarget; follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 36; }}>
      {events.length ? <ol>{events.map(event => <li key={event.seq} data-kind={event.kind} data-code={event.code}><time dateTime={event.at}>{new Date(event.at).toLocaleTimeString("zh-CN", { hour12: false })}</time><span>{activityText(event)}</span></li>)}</ol> : <p className="lh-activity-empty">等待 WorkBuddy 开始处理…</p>}
    </div>
    {notice && <p className="lh-activity-notice" role="status">{notice}</p>}
  </div>;
}
function friendlyReportText(value: string) {
  const fields: Record<string, string> = {
    "inputs.offer": "优惠活动", "inputs.target_words": "目标字数", "inputs.product_name": "产品名称",
    "inputs.industry": "行业或产品", "inputs.audience": "目标人群", "inputs.persona_direction": "人设方向",
    "inputs.persona": "人设内容", "inputs.selling_points": "产品卖点", "inputs.template_id": "写作模板",
    source_refs: "来源引用", findings: "样本分析依据", style_analysis: "风格分析", target_words: "目标字数",
  };
  // Presentation only: keep stored results, quotations and candidate bodies intact.
  const translate = (text: string) => text.replace(/\bkind\s*[=:]\s*["']?(marketing|topics|brain|scripts)["']?/g, (_, kind: keyof typeof kindNames) => `${kindNames[kind]}任务`)
    .replace(/\binputs\.(?:offer|target_words|product_name|industry|audience|persona_direction|persona|selling_points|template_id)\b|\b(?:source_refs|findings|style_analysis|target_words)\b/g, field => fields[field])
    .replace(/\bspoken_evidence\s*[=:]\s*true\b/g, "已取得口播原文")
    .replace(/\btext_kind\s*[=:]\s*["']?post_caption["']?/g, "平台发布文案")
    .replace(/\baccount_match\s*[=:]\s*true\b/g, "归属已核对")
    .replace(/\baccount_match\s*[=:]\s*false\b/g, "归属不一致")
    .replace(/\bsample-(\d+)\b/g, "样本$1")
    .replace(/\binputs\b/g, "填写资料").replace(/\btopics\b/g, "选题");
  // URLs are evidence, not prose: leave every URL token byte-for-byte intact.
  return value.split(/(https?:\/\/[^\s<>"'`]+|www\.[^\s<>"'`]+)/gi)
    .map(part => /^(?:https?:\/\/|www\.)/i.test(part) ? part : translate(part)).join("");
}
function CoverageSummary({ samples, coverage }: { samples: LearningSample[]; coverage?: LearningRun["coverage"] }) {
  const verified = samples.filter(sample => sample.account_match === true || sample.account_match === "matched").length;
  const mismatched = samples.filter(sample => sample.account_match === false).length;
  const unknown = samples.length - verified - mismatched;
  const cached = coverage?.cached_sample_count || samples.filter(sample => sample.cached_from_run_id).length;
  return <div className="lh-coverage-summary" role="note">
    <div><strong>{coverage?.mode === "deep" ? "口播样本" : "已读取样本"} {coverage?.actual ?? samples.length}{coverage?.target ? ` / 目标 ${coverage.target}` : ""}</strong>{coverage?.limited && <span className="lh-scope-warning">未达到目标范围</span>}</div>
    <p>账号归属：{verified} 个已核实{unknown > 0 ? ` · ${unknown} 个未核实` : ""}{mismatched > 0 ? ` · ${mismatched} 个与主页不一致` : ""}{cached > 0 ? `。其中 ${cached} 个复用已读取样本` : ""}。</p>
  </div>;
}
function Field({ label, required, hint, children }: { label: string; required?: boolean; hint?: string; children: ReactNode }) {
  return <label className="lh-field"><span>{label}{required && <em>必填</em>}</span>{children}{hint && <small>{hint}</small>}</label>;
}
function Words({ value, onChange, disabled }: { value: number; onChange: (value: number) => void; disabled?: boolean }) {
  return <div className="lh-word-options" role="group" aria-label="目标字数">{[200, 300, 500, 800].map(n => <button key={n} type="button" disabled={disabled} className={value === n ? "selected" : ""} aria-pressed={value === n} onClick={() => onChange(n)}>{n} 字</button>)}</div>;
}
function safeUrl(value?: string) { try { const u = new URL(value || ""); return ["https:", "http:"].includes(u.protocol) ? u.href : undefined; } catch { return undefined; } }
function normalizedSample(sample: LearningSampleInput) {
  return sample.kind === "link" ? { kind: sample.kind, url: sample.url }
    : sample.kind === "video_text" ? { kind: sample.kind, source_id: sample.source_id, text_id: sample.text_id }
    : { kind: sample.kind, title: sample.title, text: sample.text, url: sample.url, spoken_complete: sample.spoken_complete === true };
}
function sampleIdentityKey(sample: LearningSampleInput) {
  return sample.kind === "user_text" ? JSON.stringify({ kind: sample.kind, title: sample.title, text: sample.text, url: sample.url })
    : JSON.stringify(normalizedSample(sample));
}
function brainFieldsKey(value: Pick<LearningBrain, "name" | "homepage_url" | "mode" | "samples">) {
  return JSON.stringify({ name: value.name, homepage_url: value.homepage_url, mode: value.mode, samples: value.samples.map(normalizedSample) });
}
function SampleList({ samples }: { samples: LearningSample[] }) {
  return <div className="lh-sample-evidence">{samples.map((sample, index) => <details key={sample.id}>
    <summary><span>{String(index + 1).padStart(2, "0")}</span><strong>{sample.title || "样本文字"}</strong><small>{sample.text_kind === "transcript" ? "口播原文" : sample.text_kind === "post_caption" ? "发布文案" : sample.text_kind === "user_text" ? sample.spoken_complete === true ? "用户确认完整口播" : "用户提供文字" : "来源材料"}</small></summary>
    <div className="lh-sample-content"><p>{sample.author ? `作者：${sample.author} · ` : "作者信息未核实 · "}{sample.cached_from_run_id ? "复用已读取样本 · " : ""}{sample.observed_at ? `读取于 ${formatTime(sample.observed_at)}` : "已保存的样本"}</p>
      <p>{sample.account_match === true || sample.account_match === "matched" ? "账号归属已核对" : sample.account_match === false ? "来源账号与目标主页不一致，请核对是否仍应采用" : "账号归属未核实，仅作为已读取样本"}</p>
      {safeUrl(sample.source_url) && <a href={safeUrl(sample.source_url)} target="_blank" rel="noreferrer">查看来源 ↗</a>}
      {sample.limitations && <p className="lh-limitations">{friendlyReportText(Array.isArray(sample.limitations) ? sample.limitations.join("；") : sample.limitations)}</p>}
      <pre>{sample.text}</pre></div>
  </details>)}</div>;
}

export default function LearningStudio(props: Props) { return <LearningStudioForUser key={props.userId} {...props} />; }
function LearningStudioForUser(props: Props) {
  const { active, userId, onAuthError, referenceLayout = false } = props;
  const form = useLocalDraft({ userId, kind: "learning-studio", initialValue: initialForm, validate: validForm });
  const f = form.value;
  const confirm = useConfirmDialog(active);
  const [stage, setStageState] = useState<"learning" | "rewrite">(f.workspaceStage || "learning");
  const [workflowStep, setWorkflowStep] = useState<ReferenceStep>(f.workflowStep || (f.workspaceStage === "rewrite" ? 2 : 1));
  const [productionState, setProductionState] = useState<ProductionState>({ artifact: {label:"当前结果",state:"empty"},statusText:"未生成",busy:false,canNext:false,unlockedSteps:[] });
  const receiveProductionState = useCallback((value: ProductionState) => setProductionState(previous => previous.next === value.next && JSON.stringify(previous) === JSON.stringify(value) ? previous : value), []);
  function setStage(value: "learning" | "rewrite") {
    setStageState(value); setWorkflowStep(value === "rewrite" ? 2 : 1);
    form.update(previous => ({ ...previous, workspaceStage: value, workflowStep: value === "rewrite" ? 2 : 1 }));
  }
  function setProductionStep(value: ProductionStep) {
    setWorkflowStep(value); form.update(previous => ({ ...previous, workflowStep: value }));
  }
  function enterProduction(value: Omit<MediaIntent,"token">) {
    if (!referenceLayout) { props.onCreateVideo(value); return; }
    const projectId = copyActions.current?.projectId;
    if (!projectId) { setError("请先选择已确认的稿件任务"); return; }
    form.update(previous => ({ ...previous, productionProjectId: projectId, workflowStep: 3, workspaceStage: "rewrite" }));
    setWorkflowStep(3);
  }
  const [intent, setIntent] = useState<VideoCopyIntent | null>(null);
  const [manualSaving, setManualSaving] = useState(false);
  const [manualState, setManualState] = useState<ManualScriptState>({ canNext: false, busy: false, summary: "", statusText: "请填写正文", next: () => {} });
  const viewActive = useRef(active); viewActive.current = active;
  const handledProjectIntent = useRef("");
  const [executionLocation, setExecutionLocation] = useState<WorkflowLocation | null>(null);
  const [automationSetup, setAutomationSetup] = useState(false);
  const [workflowBoard, setWorkflowBoard] = useState(Boolean(referenceLayout && !props.projectIntent));
  const [detailIdentity, setDetailIdentity] = useState<WorkflowTaskIdentity | null>(null);
  const [openedCard, setOpenedCard] = useState<{id:string;projectId:string;title:string;number:string} | null>(null);
  const [arrangementNotice, setArrangementNotice] = useState<WorkflowNotice | null>(null);
  const seenOverviewRequest = useRef(props.overviewRequest);
  function showWorkflowOverview() { setAutomationSetup(false); setWorkflowBoard(true); }
  function showArrangement(value: WorkflowArrangement) {
    setArrangementNotice({...value,token:crypto.randomUUID(),message:`已安排 ${value.count} 条制作，可在下方查看进度。`});
    showWorkflowOverview();
  }
  useEffect(()=>{
    if (seenOverviewRequest.current === props.overviewRequest) return;
    seenOverviewRequest.current = props.overviewRequest;
    setArrangementNotice(null);
    showWorkflowOverview();
  },[props.overviewRequest]);
  const workflowExecution = useWorkflowExecution(f.productionProjectId, active && workflowStep <= 2 && !automationSetup, onAuthError);
  function openExecutionTarget(target: TaskTarget) {
    setWorkflowBoard(false);
    if (target.source !== "projects" && target.source !== "production") { props.onNavigateTask?.(target); return; }
    const projectId = target.project_id || target.id, step = target.step || 2;
    setExecutionLocation(target); setAutomationSetup(false); pendingProductionEntry.current = "";
    setIntent({ token: crypto.randomUUID(), project_id: projectId, step: step === 1 ? "extract" : "rewrite", run_id: target.run_id, child_id: target.child_id, navigation_only: step >= 3 });
    form.update(previous => ({ ...previous, tab: "extract", startMode: step === 1 ? "reference" : "manual", productionProjectId: projectId, workspaceStage: step === 1 ? "learning" : "rewrite", workflowStep: step }));
    setStageState(step === 1 ? "learning" : "rewrite"); setWorkflowStep(step);
  }
  const pendingProductionEntry = useRef("");
  useEffect(() => {
    const incoming = props.projectIntent;
    if (!active || !incoming || handledProjectIntent.current === incoming.token) return;
    handledProjectIntent.current = incoming.token;
    setWorkflowBoard(false);
    setAutomationSetup(false);
    pendingProductionEntry.current = incoming.step ? "" : incoming.projectId;
    const targetStep = incoming.step || 2;
    setExecutionLocation(incoming.run_id ? incoming : null);
    setIntent({ token: incoming.token, project_id: incoming.projectId, step: targetStep === 1 ? "extract" : "rewrite", run_id: incoming.run_id, child_id: incoming.child_id, navigation_only: targetStep >= 3 });
    form.update(previous => ({ ...previous, tab: "extract", startMode: targetStep === 1 ? "reference" : "manual", productionProjectId: incoming.projectId, workspaceStage: targetStep === 1 ? "learning" : "rewrite", workflowStep: targetStep }));
    setStageState(targetStep === 1 ? "learning" : "rewrite"); setWorkflowStep(targetStep);
    props.onProjectIntentHandled?.(incoming.token);
  }, [active, props.projectIntent?.token]);
  const [templates, setTemplates] = useState<LearningTemplate[]>([]);
  const [brains, setBrains] = useState<LearningBrain[]>([]);
  const [runs, setRuns] = useState<LearningRun[]>([]);
  const [historyCursor, setHistoryCursor] = useState<number | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useScopedError();
  const historyPaged = useRef(false);
  const historyBusy = useRef(false);
  const [currentRun, setCurrentRun] = useState<LearningRun | null>(null);
  const [parentRun, setParentRun] = useState<LearningRun | null>(null);
  const [samples, setSamples] = useState<LearningSample[]>([]);
  const [coverage, setCoverage] = useState<LearningRun["coverage"]>();
  const [selectedTopic, setSelectedTopic] = useState("");
  const [selectedCandidate, setSelectedCandidate] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [readError, setReadError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const [historyOpen, setHistoryOpen] = useState(false);
  const handledHistoryRequest = useRef<string | null>(null);
  const [productionHistoryRequest, setProductionHistoryRequest] = useState(0);
  const [resultOpen, setResultOpen] = useState(false);
  const [brainDetailsOpen, setBrainDetailsOpen] = useState(false);
  const resultDialog = useRef<HTMLDialogElement>(null);
  const copyActions = useRef<CopyWorkflowBridge | null>(null);
  const [copyMeta, setCopyMeta] = useState<CopyWorkflowMeta>({ projectId: null, step: "extract", artifact: { label: "当前文案", state: "empty" }, statusText: "未确认", canNext: false, busy: false });
  const receiveCopyWorkflow = useCallback((bridge: CopyWorkflowBridge) => {
    copyActions.current = bridge;
    setCopyMeta(previous => previous.projectId === bridge.projectId && previous.articleTitle === bridge.articleTitle && previous.step === bridge.step &&
      previous.artifact.label === bridge.artifact.label && previous.artifact.state === bridge.artifact.state &&
      previous.artifact.summary === bridge.artifact.summary && previous.statusText === bridge.statusText &&
      previous.canNext === bridge.canNext && previous.busy === bridge.busy ? previous : {
        projectId: bridge.projectId, articleTitle: bridge.articleTitle, step: bridge.step, artifact: bridge.artifact,
        statusText: bridge.statusText, canNext: bridge.canNext, busy: bridge.busy,
      });
  }, []);
  async function handleCopyIntent(token: string) {
    setIntent(previous => previous?.token === token ? null : previous);
    const projectId = pendingProductionEntry.current;
    if (!projectId || handledProjectIntent.current !== token) return;
    try {
      // An existing manuscript may have been edited in another window after
      // the handoff was requested. Recheck before skipping its review step.
      const detail = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`);
      if (!viewActive.current || handledProjectIntent.current !== token || pendingProductionEntry.current !== projectId) return;
      pendingProductionEntry.current = "";
      const creation = detail.creation;
      const bridge = copyActions.current;
      if (creation?.status === "approved" && creation.current_draft && creation.approved_revision === creation.current_draft.number
          && !detail.project.is_input_stale && bridge?.projectId === projectId && bridge.canNext && !bridge.busy) setProductionStep(3);
    } catch (failure) {
      if (handledProjectIntent.current !== token) return;
      pendingProductionEntry.current = "";
      if (failure instanceof ApiError && isAuthenticationError(failure)) onAuthError(failure);
    }
  }
  const [metadataReady, setMetadataReady] = useState(false);
  const [runLoading, setRunLoading] = useState(false);
  const [streamNotice, setStreamNotice] = useState("");
  const [sampleKind, setSampleKind] = useState<"link" | "video_text" | "user_text">("link");
  const [sourceProjects, setSourceProjects] = useState<VideoCopyProjectSummary[]>([]);
  const [sourceDetail, setSourceDetail] = useState<VideoCopyProjectDetail | null>(null);
  const [sampleTextId, setSampleTextId] = useState("");
  const [sourceLoading, setSourceLoading] = useState(false);
  const [pollTick, setPollTick] = useState(0);
  const alive = useRef(true);
  const locked = useRef(false);
  const readSequence = useRef(0);
  const sourceSequence = useRef(0);
  const authStopped = useRef(false);
  const copyStep = useRef<"extract" | "rewrite">(f.copyAvailable ? "rewrite" : "extract");
  useEffect(() => { alive.current = true; return () => { alive.current = false; readSequence.current++; sourceSequence.current++; }; }, []);
  const fail = useCallback((failure: unknown) => {
    if (failure instanceof ApiError && isAuthenticationError(failure)) { authStopped.current = true; onAuthError(failure); }
    else if (alive.current) setError(errorText(failure));
  }, [onAuthError]);
  const refreshMetadata = useCallback(async () => {
    const results = await Promise.allSettled([learningApi.templates(), learningApi.brains(), learningApi.runs()]);
    if (!alive.current) return;
    const errors: string[] = [];
    if (results[0].status === "fulfilled") setTemplates(results[0].value.items); else { errors.push(`模板：${errorText(results[0].reason)}`); fail(results[0].reason); }
    if (results[1].status === "fulfilled") setBrains(results[1].value.items); else { errors.push(`账号：${errorText(results[1].reason)}`); fail(results[1].reason); }
    if (results[2].status === "fulfilled") {
      const page = results[2].value;
      setRuns(previous => [...page.items, ...previous.filter(item => !page.items.some(fresh => fresh.id === item.id))]);
      if (!historyPaged.current) setHistoryCursor(page.next_cursor ?? null);
    } else { errors.push(`记录：${errorText(results[2].reason)}`); fail(results[2].reason); }
    setReadError(errors.join("；")); setMetadataReady(errors.length === 0);
  }, [fail]);
  async function loadOlderHistory() {
    if (historyBusy.current || historyCursor === null || authStopped.current) return;
    historyBusy.current = true; setHistoryLoading(true); setHistoryError("");
    try {
      const page = await learningApi.runs({ before: historyCursor });
      if (!alive.current) return;
      historyPaged.current = true;
      setRuns(previous => [...previous, ...page.items.filter(item => !previous.some(saved => saved.id === item.id))]);
      setHistoryCursor(page.next_cursor ?? null);
    } catch (failure) {
      if (alive.current) setHistoryError(errorText(failure));
      if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure);
    } finally { historyBusy.current = false; if (alive.current) setHistoryLoading(false); }
  }
  useEffect(() => { if (active && !authStopped.current) void refreshMetadata(); }, [active, refreshMetadata]);
  const hasBackgroundRun = runs.some(run => running(run));
  useEffect(() => {
    if (!active || !hasBackgroundRun || authStopped.current) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const result = await learningApi.runs();
        if (!stopped && alive.current) {
          setRuns(previous => [...result.items, ...previous.filter(item => !result.items.some(fresh => fresh.id === item.id))]);
          if (!historyPaged.current) setHistoryCursor(result.next_cursor ?? null);
        }
      }
      catch (failure) { if (!stopped) fail(failure); }
      if (!stopped && !authStopped.current) timer = setTimeout(() => void poll(), 3500);
    }
    timer = setTimeout(() => void poll(), 3500);
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, hasBackgroundRun, fail]);
  const runId = f.selectedRuns[f.tab] || "";
  useEffect(() => {
    const seq = ++readSequence.current;
    setCurrentRun(null); setParentRun(null); setSamples([]); setCoverage(undefined); setSelectedTopic(""); setSelectedCandidate("");
    if (!active || !runId || authStopped.current) { setRunLoading(false); return; }
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    setRunLoading(true);
    async function read() {
      try {
        const { run } = await learningApi.run(runId);
        if (stopped || !alive.current || seq !== readSequence.current) return;
        setCurrentRun(previous => previous?.id === run.id ? { ...run, events: mergeActivity(previous.events, run.events) } : run); setRunLoading(false);
        setRuns(previous => [run, ...previous.filter(item => item.id !== run.id)]);
        if (running(run)) timer = setTimeout(() => void read(), 2500);
        else if (waitingWorkBuddy(run) && (!referenceLayout || resultOpen)) timer = setTimeout(() => void read(), 20000);
        else if (run.kind === "brain") void learningApi.brains().then(result => { if (!stopped && alive.current) setBrains(result.items); }).catch(fail);
      } catch (failure) {
        if (!stopped && alive.current && seq === readSequence.current) { setRunLoading(false); fail(failure); if (!authStopped.current) timer = setTimeout(() => void read(), 7000); }
      }
    }
    void read();
    return () => { stopped = true; clearTimeout(timer); };
  }, [active, runId, pollTick, fail, referenceLayout, resultOpen]);
  useEffect(() => {
    if (!active || !runId || currentRun?.id !== runId || !running(currentRun) || authStopped.current) return;
    const controller = new AbortController();
    let stopped = false;
    let retry: ReturnType<typeof setTimeout>;
    let after = Math.max(0, ...(currentRun.events || []).map(event => event.seq));
    setStreamNotice("");
    async function connect() {
      try {
        for await (const event of streamLearningRunEvents(runId, after, controller.signal)) {
          if (stopped) return;
          after = Math.max(after, event.seq);
          setCurrentRun(previous => previous?.id === runId ? { ...previous, events: mergeActivity(previous.events, [event]) } : previous);
          setStreamNotice("");
        }
        if (stopped) return;
        const { run } = await learningApi.run(runId);
        if (stopped) return;
        setCurrentRun(previous => previous?.id === runId ? { ...run, events: mergeActivity(previous.events, run.events) } : previous);
        if (!running(run)) return;
      } catch (failure) {
        if (stopped || controller.signal.aborted) return;
        if (failure instanceof ApiError && isAuthenticationError(failure)) { fail(failure); return; }
        setStreamNotice("实时进度暂未更新，正在重新连接。已显示的内容已保留。");
      }
      if (!stopped) retry = setTimeout(() => void connect(), 1500);
    }
    void connect();
    return () => { stopped = true; controller.abort(); clearTimeout(retry); };
  }, [active, runId, currentRun?.id, currentRun?.status, fail]);
  useEffect(() => {
    if (!active || !currentRun || running(currentRun)) return;
    let stopped = false;
    const run = currentRun;
    if (run.parent_run_id) void learningApi.run(run.parent_run_id).then(result => { if (!stopped && alive.current) { setParentRun(result.run); setCoverage(run.result?.coverage || result.run.result?.coverage); } }).catch(fail);
    setSamples(run.samples || []); setCoverage(run.result?.coverage || run.coverage);
    return () => { stopped = true; };
  }, [active, currentRun?.id, currentRun?.status, fail]);
  useEffect(() => {
    if (!historyOpen) return;
    const close = (event: KeyboardEvent) => { if (event.key === "Escape") setHistoryOpen(false); };
    window.addEventListener("keydown", close); return () => window.removeEventListener("keydown", close);
  }, [historyOpen]);
  const conflict = form.status.state === "conflict";
  const disabled = Boolean(busy || conflict || authStopped.current);
  function change<K extends keyof FormDraft>(key: K, value: FormDraft[K]) { form.update(previous => ({ ...previous, [key]: value })); }
  function selectTab(tab: Tab) { form.update(previous => ({ ...previous, tab, startMode: "reference" })); setStage("learning"); setError(""); setNotice(""); setResultOpen(false); }
  function rememberRun(run: LearningRun, tab = f.tab) {
    form.update(previous => ({ ...previous, selectedRuns: { ...previous.selectedRuns, [tab]: run.id }, pending: undefined }));
    setRuns(previous => [run, ...previous.filter(item => item.id !== run.id)]);
    setCurrentRun(run); setPollTick(t => t + 1); setResultOpen(true);
  }
  async function execute(label: string, action: () => Promise<void>) {
    if (locked.current || conflict || authStopped.current) return;
    locked.current = true; setBusy(label); setError(""); setNotice("");
    try { await action(); } catch (failure) { fail(failure); if (failure instanceof ApiError && failure.status === 409) void refreshMetadata(); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function submitRun(input: LearningRunInput, tab = f.tab) {
    const payload = JSON.stringify(input);
    const requestId = f.pending?.payload === payload ? f.pending.requestId : crypto.randomUUID();
    form.update(previous => ({ ...previous, pending: { payload, requestId } }));
    const { run } = await learningApi.start({ ...input, request_id: requestId });
    if (alive.current) rememberRun(run, tab);
  }
  function topicInputs(): LearningInputs { return { industry: f.industry.trim(), persona_direction: f.personaDirection.trim(), persona: f.persona.trim(), audience: f.audience.trim() }; }
  function marketingInputs(): LearningInputs { return { product_name: f.product.trim(), audience: f.marketingAudience.trim(), selling_points: f.sellingPoints.trim(), persona: f.marketingPersona.trim(), offer: f.offer.trim(), template_id: f.templateId, target_words: f.targetWords }; }
  async function saveBrain(andLearn: boolean) {
    const homepage = f.homepage.trim();
    const oldAutomaticName = f.brainNameSource && f.brainNameSource !== "manual" && f.brainName === f.brainSavedName && homepage !== f.brainNameHomepage;
    const fields = { name: oldAutomaticName ? "" : f.brainName.trim(), homepage_url: homepage, mode: f.mode, samples: f.samples };
    if (!fields.homepage_url && !fields.samples.length) throw new Error("提供公开主页或加入实际样本后继续。");
    if (fields.homepage_url && !/^https:\/\/(?:www\.)?douyin\.com\/user\/[^/?#]+(?:[/?#].*)?$/.test(fields.homepage_url)) throw new Error("请填写标准的抖音 HTTPS 账号主页地址（/user/），或留空后补充实际样本。");
    if (!fields.homepage_url && !fields.name) {
      setBrainDetailsOpen(true);
      throw new Error("未提供主页时，请填写账号名称，便于识别这些样本所属的账号。");
    }
    if (f.sampleLinks.trim() || f.sampleText.trim()) throw new Error("补充样本尚未添加，请先点击「加入样本」或清空未添加内容。");
    const payload = brainFieldsKey(fields);
    const requestId = f.brainPending?.payload === payload ? f.brainPending.requestId : crypto.randomUUID();
    if (!f.brainId) form.update(previous => ({ ...previous, brainPending: { payload, requestId } }));
    const saved = brains.find(brain => brain.id === f.brainId && brain.version === f.brainVersion);
    const { brain } = saved && brainFieldsKey(saved) === payload ? { brain: saved } : f.brainId
      ? await learningApi.saveBrain(f.brainId, { ...fields, expected_version: f.brainVersion })
      : await learningApi.createBrain({ ...fields, request_id: requestId });
    if (!alive.current) return;
    form.update(previous => ({ ...previous, brainId: brain.id, brainVersion: brain.version,
      brainName: previous.brainName === f.brainName ? brain.name : previous.brainName,
      homepage: previous.homepage === f.homepage ? brain.homepage_url : previous.homepage,
      brainSavedName: brain.name, brainNameSource: brain.name_source, brainNameHomepage: brain.homepage_url, brainPending: undefined }));
    setBrains(previous => [brain, ...previous.filter(item => item.id !== brain.id)]);
    if (brain.name_notice) setNotice(brain.name_notice);
    if (andLearn) await submitRun({ kind: "brain", inputs: {}, brain_id: brain.id, brain_version: brain.version }, "brain");
    else setNotice(brain.name_notice || "账号资料已保存，已有学习报告仍保留。");
  }
  async function openBrain(brain: LearningBrain) {
    const hasChanges = f.brainName || f.homepage || f.samples.length || f.sampleLinks || f.sampleText;
    if (hasChanges && !await confirm({ title: "切换账号资料？", message: "当前表单将替换为所选账号已保存的资料。尚未保存的修改需要先保存。", confirmLabel: "切换账号", cancelLabel: "继续编辑" })) return;
    form.update(previous => ({ ...previous, brainId: brain.id, brainVersion: brain.version, brainName: brain.name,
      brainSavedName: brain.name, brainNameSource: brain.name_source, brainNameHomepage: brain.homepage_url,
      homepage: brain.homepage_url, mode: brain.mode, samples: brain.samples, sampleLinks: "", sampleText: "", sampleTitle: "", sampleUrl: "", sampleSpokenComplete: false,
      selectedRuns: { ...previous.selectedRuns, brain: brain.latest_run_id || "" } }));
    setNotice(brain.name_notice || "");
    if (brain.latest_run_id) setResultOpen(true);
  }
  async function newBrain() {
    if ((f.brainName || f.homepage || f.samples.length) && !await confirm({ title: "新建账号档案？", message: "未保存的表单修改将被清空，已经保存的账号和报告会保留。", confirmLabel: "新建账号", cancelLabel: "继续编辑" })) return;
    form.update(previous => ({ ...previous, brainId: "", brainVersion: 0, brainName: "", brainSavedName: undefined, brainNameSource: undefined, brainNameHomepage: undefined, homepage: "", mode: "shallow", samples: [], sampleLinks: "", sampleText: "", sampleTitle: "", sampleUrl: "", sampleSpokenComplete: false, brainPending: undefined, selectedRuns: { ...previous.selectedRuns, brain: "" } }));
    setResultOpen(false); setNotice("");
  }
  async function archiveBrain(brain: LearningBrain) {
    if (!await confirm({ title: `删除「${brain.name}」？`, message: "账号将从资料库移除。旧报告、候选文案和已选用稿件仍保留。", confirmLabel: "删除账号", cancelLabel: "保留", tone: "danger" })) return;
    await execute("delete-brain", async () => {
      await learningApi.deleteBrain(brain.id, brain.version);
      if (!alive.current) return;
      setBrains(previous => previous.filter(item => item.id !== brain.id));
      if (f.brainId === brain.id) form.update(previous => ({ ...previous, brainId: "", brainVersion: 0, brainName: "", brainSavedName: undefined, brainNameSource: undefined, brainNameHomepage: undefined, homepage: "", samples: [], sampleLinks: "", sampleText: "", sampleTitle: "", sampleUrl: "", sampleSpokenComplete: false }));
      setNotice("账号已删除，历史生成记录仍可查看。");
    });
  }
  async function loadSources() {
    setSourceLoading(true); setError("");
    try { const result = await api<{ items: VideoCopyProjectSummary[] }>("/video-copy/projects"); if (alive.current) setSourceProjects(result.items.filter(item => item.source_id)); }
    catch (failure) { fail(failure); } finally { if (alive.current) setSourceLoading(false); }
  }
  async function selectSource(projectId: string) {
    const seq = ++sourceSequence.current;
    setSourceDetail(null); setSampleTextId("");
    if (!projectId) return;
    setSourceLoading(true);
    try { const detail = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`); if (alive.current && seq === sourceSequence.current) { setSourceDetail(detail); setSampleTextId(detail.project.text_id || detail.texts.at(-1)?.id || ""); } }
    catch (failure) { fail(failure); } finally { if (alive.current && seq === sourceSequence.current) setSourceLoading(false); }
  }
  function addSamples() {
    setError("");
    let added: LearningSampleInput[] = [];
    if (sampleKind === "link") {
      const links = [...new Set(f.sampleLinks.split(/\r?\n/).map(value => value.trim()).filter(Boolean))];
      if (!links.length || links.some(url => !safeUrl(url))) { setError("每行填写一个有效的作品地址。"); return; }
      added = links.map(url => ({ kind: "link", url }));
    } else if (sampleKind === "user_text") {
      if (!f.sampleTitle.trim() || f.sampleText.trim().length < 40 || (f.sampleUrl.trim() && !safeUrl(f.sampleUrl))) { setError("填写样本名称和至少 40 字实际作品文字；来源地址可选，填写时须为有效链接。"); return; }
      added = [{ kind: "user_text", title: f.sampleTitle.trim(), text: f.sampleText.trim(), url: f.sampleUrl.trim(), spoken_complete: f.sampleSpokenComplete === true }];
    } else {
      if (!sourceDetail?.source || !sampleTextId) { setError("先选择一个提取任务和原文版本。"); return; }
      added = [{ kind: "video_text", source_id: sourceDetail.source.id, text_id: sampleTextId }];
    }
    const newCount = added.filter(sample => !f.samples.some(old => sampleIdentityKey(old) === sampleIdentityKey(sample))).length;
    if (f.samples.length + newCount > 20) { setError("一个账号最多添加 20 个补充样本，请先移除不需要的样本。"); return; }
    form.update(previous => {
      const samples = [...previous.samples];
      for (const sample of added) {
        const duplicate = samples.findIndex(old => sampleIdentityKey(old) === sampleIdentityKey(sample));
        if (duplicate < 0) samples.push(sample);
        else if (sample.kind === "user_text") samples[duplicate] = sample;
      }
      return { ...previous, samples, sampleLinks: "", sampleTitle: "", sampleText: "", sampleUrl: "", sampleSpokenComplete: false };
    });
  }
  function confirmSampleSpokenComplete(index: number, confirmed: boolean) {
    form.update(previous => ({ ...previous, samples: previous.samples.map((sample, sampleIndex) =>
      sampleIndex === index && sample.kind === "user_text" ? { ...sample, spoken_complete: confirmed } : sample) }));
  }
  async function adopt(candidate: LearningCandidate) {
    if (!currentRun) return;
    const run = currentRun;
    const key = `${run.id}:${candidate.id}`;
    const requestId = f.adoptionRequests[key] || crypto.randomUUID();
    await execute("adopt", async () => {
      form.update(previous => ({ ...previous, adoptionRequests: { ...previous.adoptionRequests, [key]: requestId } }));
      const result = await learningApi.adopt(run.id, candidate.id, requestId);
      if (!alive.current) return;
      setIntent({ token: crypto.randomUUID(), project_id: result.project.id, step: "rewrite" }); setResultOpen(false); setStage("rewrite");
    });
  }
  const topicRun = currentRun?.kind === "scripts" ? parentRun : currentRun;
  const candidate = currentRun?.result?.candidates.find(item => item.id === selectedCandidate);
  const topic = topicRun?.result?.topics.find(item => item.id === selectedTopic);
  const activeOther = runs.find(item => running(item) && item.id !== currentRun?.id);
  const manualStart = stage === "learning" && !!f.startMode && f.startMode !== "reference";
  const importing = manualStart && (f.startMode === "saved" || f.startMode === "article");
  const lastArticle = useRef<{ projectId: string; articleId: string } | null>(null);
  function openScriptProject(id: string, articleId?: string) {
    if (articleId) lastArticle.current = { projectId: id, articleId };
    pendingProductionEntry.current = "";
    setExecutionLocation(null);
    setIntent({ token: crypto.randomUUID(), project_id: id, step: "rewrite" });
    form.update(previous => ({ ...previous, tab: "extract", productionProjectId: id,
      projectAspects: bindAspectToProject(previous, id, aspectProject), workspaceStage: "rewrite", workflowStep: 2 }));
    setStageState("rewrite"); setWorkflowStep(2); setManualSaving(false);
  }
  const aspectProject = (manualStart ? f.productionProjectId : copyMeta.projectId || f.productionProjectId) || "new-draft";
  function rememberAspect(project: string, aspect: VideoAspect) {
    return form.update(previous => ({...previous,projectAspects:{...previous.projectAspects,[project]:aspect}}));
  }
  async function chooseStartingAspect(aspect: VideoAspect) {
    const prior = f.projectAspects?.[aspectProject];
    if (prior && prior !== aspect && !await confirm({
      title:"修改成片比例？", message:"之后会按新比例筛选形象和剪辑模板。已有稿件、配音和成片会保留。",
      confirmLabel:"确认修改", cancelLabel:"保留原比例",
    })) return;
    rememberAspect(aspectProject,aspect);
  }
  const copyVisible = !manualStart && (stage === "rewrite" || f.tab === "extract");
  useEffect(() => {
    const request = props.historyRequest;
    if (request && active) setWorkflowBoard(false);
    if (!active || !request || handledHistoryRequest.current === request.token) return;
    if (request.kind === "tasks" && workflowStep <= 2 && !copyVisible) {
      // The project drawer belongs to the source/editor workspace. Keep its
      // mounted component and unsaved text while bringing that workspace forward.
      selectTab("extract");
      return;
    }
    if (request.kind === "tasks" && workflowStep <= 2 && !copyActions.current) return;
    handledHistoryRequest.current = request.token;
    if (request.kind === "generations") {
      if (request.runId) {
        void learningApi.run(request.runId).then(({ run }) => {
          if (!alive.current) return;
          rememberRun(run);
          const tab: Tab = run.kind === "marketing" ? "marketing" : run.brain_id ? "brain" : "topics";
          form.update(previous => ({ ...previous, tab, selectedRuns: { ...previous.selectedRuns, [tab]: run.id } }));
          setStage("learning"); setHistoryOpen(false); setResultOpen(true);
        }).catch(onAuthError);
        return;
      }
      if (workflowStep >= 3) setStage("learning");
      setHistoryOpen(true);
      void refreshMetadata();
    } else if (workflowStep >= 3) setProductionHistoryRequest(value => value + 1);
    else copyActions.current?.openHistory();
  }, [active, props.historyRequest, workflowStep, copyVisible, copyMeta, refreshMetadata]);
  const selectedBrain = brains.find(item => item.id === f.brainId);
  useEffect(() => {
    if (!selectedBrain || selectedBrain.version !== f.brainVersion || !f.brainNameSource || f.brainNameSource === "manual" ||
      !selectedBrain.name_source || selectedBrain.name_source === "manual" || selectedBrain.homepage_url !== f.brainNameHomepage ||
      selectedBrain.name === f.brainSavedName && selectedBrain.name_source === f.brainNameSource) return;
    // Account metadata can improve as matching samples arrive. Keep user edits intact.
    form.update(previous => ({ ...previous,
      brainName: previous.brainName === previous.brainSavedName ? selectedBrain.name : previous.brainName,
      brainSavedName: selectedBrain.name, brainNameSource: selectedBrain.name_source }));
    setNotice(selectedBrain.name_notice || "");
  }, [selectedBrain, f.brainVersion, f.brainNameSource, f.brainNameHomepage, f.brainSavedName, form.update]);
  const brainConflict = Boolean(selectedBrain && selectedBrain.version !== f.brainVersion);
  const sourceTexts: VideoSourceText[] = sourceDetail?.texts?.length ? sourceDetail.texts : sourceDetail?.source?.texts || [];
  const currentStatus = currentRun ? statusNames[currentRun.status] : "尚未生成";
  const recoveryPanel = currentRun ? <WorkBuddyRecovery key={currentRun.id} sourceRun={currentRun} disabled={disabled}
    onAuthError={onAuthError} onCreated={run => rememberRun(run)} onOpenConnection={props.onOpenConnection}/> : null;

  useEffect(() => {
    const dialog = resultDialog.current;
    if (!dialog || !referenceLayout) return;
    if (active && resultOpen && !copyVisible && (currentRun || runLoading)) {
      if (!dialog.open) dialog.showModal();
    } else if (dialog.open) dialog.close();
  }, [active, referenceLayout, resultOpen, copyVisible, currentRun?.id, runLoading]);

  const canAdvance = manualStart ? manualState.canNext && !manualSaving : copyVisible ? copyMeta.canNext && !copyMeta.busy : Boolean(candidate && currentRun?.status === "completed" && !disabled);
  const workflowArtifact: ReferenceArtifact = manualStart ? { label: "我的稿件", state: manualSaving ? "running" : manualState.summary ? "editing" : "empty", summary: manualState.summary } : copyVisible ? copyMeta.artifact : {
    label: "当前文案", state: running(currentRun) || waitingWorkBuddy(currentRun) ? "running" : currentRun?.status === "failed" ? "failed" : candidate ? "editing" : "empty",
    summary: candidate?.body || (currentRun && currentRun.status !== "completed" ? currentStatus : undefined),
  };
  function advanceWorkflow() {
    if (workflowStep >= 3) {
      if (productionState.canNext && !productionState.busy && workflowStep < 7) productionState.next?.();
      return;
    }
    if (!canAdvance) return;
    if (manualStart) manualState.next();
    else if (copyVisible) copyActions.current?.next();
    else if (candidate) void adopt(candidate);
  }
  function changeWorkflowStep(step: ReferenceStep) {
    if (step >= 3) {
      if (workflowStep === 6 && step === 7) advanceWorkflow();
      else if (workflowStep >= 3 && productionState.unlockedSteps?.includes(step) && !productionState.busy) setProductionStep(step as ProductionStep);
      else if (!manualStart && step === 3 && copyMeta.step === "rewrite" && copyMeta.canNext && !copyMeta.busy) copyActions.current?.next();
      return;
    }
    if (step === 1) setStage("learning");
    if (step === 2 && importing) { advanceWorkflow(); return; }
    if (step === 2 && (workflowStep >= 3 || Boolean(f.productionProjectId && copyMeta.projectId === f.productionProjectId))) setStage("rewrite");
    else if (step === 2 && stage !== "rewrite") advanceWorkflow();
  }
  async function startNewTask(aspect?: VideoAspect) {
    if (disabled || manualSaving || (workflowStep <= 2 && !manualStart && copyMeta.busy)) return;
    if (!await confirm({ title: "开始新任务？", message: "当前工作区将回到选择内容来源。已保存的任务、账号和生成记录会保留，可从历史记录再次打开。", confirmLabel: "开始新任务", cancelLabel: "继续当前任务" })) return;
    const created = await copyActions.current?.newTask();
    if (!created) {
      if (alive.current) setError("新任务未创建，当前内容已保留。请稍后重试。");
      return;
    }
    setIntent(null); setResultOpen(false); setSelectedCandidate(""); setSelectedTopic("");
    setWorkflowBoard(false); setAutomationSetup(false); setExecutionLocation(null);
    form.update(previous => ({ ...previous, tab: "extract", startMode: "reference", workspaceStage: "learning", copyAvailable: false, workflowStep: 1, productionProjectId: typeof created === "string" ? created : "", projectAspects: typeof created === "string" && aspect ? {...previous.projectAspects,[created]:aspect} : previous.projectAspects }));
    setWorkflowStep(1); setStageState("learning"); setError(""); setNotice("");
  }
  const brainLibrary = <div className="lh-brain-library"><div className="lh-section-label"><h3>{referenceLayout ? "已添加档案" : "已添加的账号"}</h3><span>{brains.length}{referenceLayout ? " 个" : ""}</span></div>{!brains.length && <p className="lh-form-note">还没有账号档案。</p>}<div className="lh-brain-library-items">{brains.map(brain => <div key={brain.id} className={brain.id === f.brainId ? "lh-brain-item selected" : "lh-brain-item"}>
    <button type="button" data-brain-id={brain.id} disabled={disabled} onClick={() => void openBrain(brain)}>{referenceLayout && <span className="lh-brain-avatar" aria-hidden="true">{brain.name.slice(0, 1)}</span>}<span className="lh-brain-description"><strong>{brain.name}{referenceLayout && <span className="lh-brain-mode">{brain.mode === "deep" ? "深度学习" : "浅度学习"}</span>}</strong><small>{referenceLayout ? `创建时间：${new Date(brain.created_at).toLocaleDateString("zh-CN")}` : `${brain.mode === "deep" ? "深度学习" : "浅度学习"} · v${brain.version}`}</small></span></button>
    {referenceLayout && <button type="button" className="lh-brain-analyze" disabled={disabled} onClick={() => void openBrain(brain)}>{brain.latest_run_id ? "分析" : "编辑"}</button>}<button className="lh-text-button lh-brain-delete" type="button" disabled={disabled || runs.some(run => run.brain_id === brain.id && running(run))} onClick={() => void archiveBrain(brain)} aria-label={`删除 ${brain.name}`}>{referenceLayout ? <img src={new URL("./reference-clone/icons/trash.svg", import.meta.url).href} alt="" /> : "删除"}</button>{referenceLayout && <p className="lh-brain-homepage" title={brain.homepage_url}>{brain.homepage_url || `${brain.samples.length} 个补充样本`}</p>}
  </div>)}</div></div>;
  const brainNameField = <Field label={f.homepage.trim() ? "账号名称（选填）" : "账号名称"} required={!f.homepage.trim()} hint={f.homepage.trim() ? "留空自动识别主页昵称，也可填写自定义备注。" : "仅提供样本时，需要填写账号名称。"}><input maxLength={100} value={f.brainName} onChange={event => change("brainName", event.target.value)} placeholder={f.homepage.trim() ? "留空自动识别，也可自定义名称" : "填写账号名称或自定义备注"} /></Field>;

  const resultPane = <section className="lh-result-pane" aria-busy={runLoading}>
          <div className="lh-pane-heading"><div><span className="lh-kicker">{referenceLayout ? f.tab === "marketing" ? "自由创作文案" : currentRun?.kind === "scripts" ? "选择文案" : f.tab === "brain" ? "IP选题分析" : "爆款选题" : f.tab === "brain" ? "样本与分析" : currentRun?.kind === "scripts" || f.tab === "marketing" ? "候选文案" : "选题结果"}</span><h2>{currentRun?.kind === "scripts" || f.tab === "marketing" ? "选择一份，继续写稿" : f.tab === "brain" ? "理解账号的表达方式" : "找到值得讲的角度"}</h2></div><span className={`lh-status ${currentRun?.status || "empty"}`}>{runLoading ? "正在读取" : currentStatus}</span></div>
          {runLoading ? <div className="lh-loading" role="status"><div/><div/><div/><p>正在读取已保存的结果…</p></div> : !currentRun ? <div className="lh-empty"><span className="lh-empty-number">{f.tab === "marketing" ? "03" : "05"}</span><h3>{f.tab === "brain" ? "先建立一个账号学习档案" : f.tab === "marketing" ? "三种表达，从这里开始" : "下一条内容，从一个好选题开始"}</h3><p>{f.tab === "brain" ? "分析后可查看参考作品、风格分析和推荐选题。" : f.tab === "marketing" ? "填写左侧产品资料，比较三份完整口播文案。" : "填写你的行业，获得内容机会、开头钩子和人设角度。"}</p></div> : <>
            <div className="lh-run-meta"><span>{formatTime(currentRun.created_at)} · {kindNames[currentRun.kind]}{currentRun.brain_snapshot?.name || currentRun.inputs.product_name || currentRun.inputs.industry ? ` · ${currentRun.brain_snapshot?.name || currentRun.inputs.product_name || currentRun.inputs.industry}` : ""}</span><button type="button" className="lh-text-button" onClick={() => { setResultOpen(false); setHistoryOpen(true); }}>查看旧批次</button></div>
            {!running(currentRun) && Boolean(currentRun.events?.length) && <details className="lh-activity-history"><summary>查看 WorkBuddy 处理进度 · {currentRun.events?.length} 条</summary><ActivityLog events={currentRun.events || []} live={false}/></details>}
            {running(currentRun) ? <div className="lh-generating"><div className="lh-progress-line"/><h3>WorkBuddy 正在{currentRun.kind === "brain" ? "读取样本并分析账号" : currentRun.kind === "topics" ? "整理选题方向" : "创作文案"}</h3><p>可以切换页面，处理进度和结果会保存在生成记录里。</p><ActivityLog events={currentRun.events || []} live visible={!referenceLayout || resultOpen} notice={streamNotice}/><button type="button" className="secondary lh-cancel-run" disabled={disabled} onClick={() => void execute("cancel", async () => { const result = await learningApi.cancel(currentRun.id); if (alive.current) rememberRun(result.run); })}>取消任务</button></div> : waitingWorkBuddy(currentRun) ? recoveryPanel : !(["completed", "incomplete"].includes(currentRun.status)) ? <><div className="lh-empty lh-failed"><h3>{currentStatus}</h3><RawModelOutput text={currentRun.raw_output} truncated={currentRun.raw_output_truncated} /><p>{currentRun.error?.message || "输入和此前的结果仍保留，可以重新尝试。"}</p>{currentRun.can_retry_save && <button type="button" className="primary" disabled={disabled} onClick={() => void execute("retry-save", async () => { const result = await learningApi.retrySave(currentRun.id); if (alive.current) rememberRun(result.run); })}>恢复保存已有文案</button>}<button type="button" className="primary" disabled={disabled || Boolean(activeOther)} onClick={() => void execute("retry", () => submitRun({ kind: currentRun.kind, inputs: currentRun.inputs, ...(currentRun.brain_id ? { brain_id: currentRun.brain_id, brain_version: currentRun.brain_version || undefined } : {}), ...(currentRun.parent_run_id ? { parent_run_id: currentRun.parent_run_id, topic_id: currentRun.topic_id || undefined } : {}) }))}>重新尝试</button></div>{(currentRun.status === "failed" || currentRun.status === "interrupted" || currentRun.status === "cancelled" && currentRun.execution_mode === "workbuddy") && recoveryPanel}{samples.length > 0 && <details className="lh-evidence lh-failed-evidence"><summary>已保留的读取样本 · {samples.length} 个</summary><p className="lh-coverage">本次任务尚未完成，已读取的样本保留供核对和重试使用。</p><SampleList samples={samples}/></details>}</> : <div className="lh-results">
              {currentRun.status === "incomplete" && <div className="lh-review-notes lh-incomplete-banner" role="status"><strong>账号分析尚未完成</strong><p>符合要求的样本 {coverage?.actual ?? samples.length} / {coverage?.target ?? (currentRun.brain_snapshot?.mode === "deep" ? 5 : 3)} 份样本。以下是部分结果，补足样本后才能继续生成口播文案。</p><p>{currentRun.source_catalog?.message || "请补充该账号的作品链接，或重新分析以继续读取。已有原文会保留复用。"}</p><button type="button" className="secondary" disabled={disabled || Boolean(activeOther)} onClick={() => void execute("retry", () => submitRun({ kind: "brain", inputs: {}, brain_id: currentRun.brain_id!, brain_version: currentRun.brain_version || undefined }))}>继续分析</button>{currentRun.brain_snapshot?.homepage_url && <button type="button" className="lh-text-button" disabled={disabled || Boolean(activeOther)} onClick={() => void execute("browser", async () => { const result = await learningApi.openBrowser(currentRun.brain_snapshot!.homepage_url); if (alive.current) setNotice(result.message); })}>打开专用抖音浏览器</button>}</div>}
              {currentRun.result?.account_profile && <div className="lh-analysis"><h3>对标账号定位</h3>{([['industry', '行业领域'], ['audience', '内容受众'], ['offering', '产品与服务'], ['persona', '人设定位']] as const).map(([key, label]) => { const insight = currentRun.result!.account_profile![key]; return <section key={key}><h4>{label} · {insight.certainty === "observed" ? "原文可见" : insight.certainty === "inferred" ? "基于内容推断" : "参考内容不足"}</h4><p>{insight.conclusion}</p><small>{insight.source_refs.length ? `依据：${insight.source_refs.map(ref => `样本 ${samples.findIndex(sample => sample.id === ref) + 1}`).join("、")}` : "还没有可供分析的作品内容"}</small></section>; })}</div>}
              {!!currentRun.result?.limitations?.length && <details key={currentRun.id} className="lh-review-notes"><summary>需核对的事项（{currentRun.result.limitations.length}）</summary><ul>{currentRun.result.limitations.map((note, index) => <li key={index}>{friendlyReportText(note)}</li>)}</ul></details>}
              {currentRun.kind === "scripts" && parentRun && <button type="button" className="lh-text-button lh-return-topics" onClick={() => rememberRun(parentRun)}>← 返回本批选题</button>}
              {samples.length > 0 && <CoverageSummary samples={samples} coverage={coverage}/>}
              {currentRun.result?.style_analysis && <div className="lh-analysis"><h3>账号风格</h3><p>{friendlyReportText(currentRun.result.style_analysis)}</p></div>}
              {currentRun.result?.findings?.length ? <details className="lh-findings"><summary>查看风格依据 · {currentRun.result.findings.length} 条</summary>{currentRun.result.findings.map((finding, index) => <div key={`${finding.sample_id}:${index}`}><blockquote>{finding.excerpt}</blockquote><p>{friendlyReportText(finding.observation)}</p><small>样本 {samples.findIndex(sample => sample.id === finding.sample_id) >= 0 ? samples.findIndex(sample => sample.id === finding.sample_id) + 1 : finding.sample_id.slice(0, 8)}</small></div>)}</details> : null}
              {samples.length > 0 && <details className="lh-evidence"><summary>查看实际样本 · {samples.length} 个</summary><SampleList samples={samples}/></details>}
              {currentRun.result?.opportunity && <div className="lh-opportunity"><span>内容机会</span><p>{friendlyReportText(currentRun.result.opportunity)}</p></div>}
              {!!currentRun.result?.topics.length && <><div className="lh-section-label"><h3>推荐选题</h3><button type="button" className="lh-text-button" disabled={disabled || Boolean(activeOther)} onClick={() => void execute("regenerate", () => submitRun({ kind: currentRun.kind, inputs: currentRun.inputs, ...(currentRun.brain_id ? { brain_id: currentRun.brain_id, brain_version: currentRun.brain_version || undefined } : {}) }))}>换一批</button></div>
                <div className="lh-topic-list">{currentRun.result.topics.map((item, index) => <label key={item.id} className={selectedTopic === item.id ? "lh-topic selected" : "lh-topic"}><input type="radio" name={`topic-${currentRun.id}`} value={item.id} checked={selectedTopic === item.id} onChange={() => setSelectedTopic(item.id)}/><span className="lh-topic-index">{String(index + 1).padStart(2, "0")}</span><span className="lh-topic-copy"><strong>{item.title}</strong><span><em>开头钩子</em>{item.hook}</span><span><em>人设角度</em>{item.angle}</span></span></label>)}</div>
                <footer className="lh-result-footer"><div>{!topic && <strong>选择一个想讲的主题</strong>}<Words value={f.targetWords} onChange={value => change("targetWords", value)} disabled={disabled}/></div><button type="button" className="primary" disabled={disabled || currentRun.status !== "completed" || !selectedTopic || Boolean(activeOther)} onClick={() => void execute("scripts", () => submitRun({ kind: "scripts", inputs: { target_words: f.targetWords }, parent_run_id: currentRun.id, topic_id: selectedTopic }))}>{currentRun.status === "incomplete" ? "补足样本后可生成文案" : "生成口播文案 →"}</button></footer>
              </>}
              {!!currentRun.result?.candidates.length && <><div className="lh-candidate-tabs" role="group" aria-label="选择候选文案">{currentRun.result.candidates.map((item, index) => <button key={item.id} type="button" className={selectedCandidate === item.id ? "selected" : ""} aria-pressed={selectedCandidate === item.id} onClick={() => setSelectedCandidate(item.id)}><span>方案 {index + 1}</span><strong>{item.title}</strong><small>{countCopyWords(item.body)} 字</small></button>)}</div>
                {candidate ? <article className="lh-candidate-document"><div><span>口播文案</span><button type="button" className="lh-text-button" onClick={() => void navigator.clipboard.writeText(candidate.body).then(() => setNotice("文案已复制。")).catch(() => setError("复制失败，请选中文字后按 Ctrl + C。"))}>复制全文</button></div><h3>{candidate.title}</h3><pre>{candidate.body}</pre>{candidate.notes && <p className="lh-candidate-notes">{friendlyReportText(candidate.notes)}</p>}</article> : <div className="lh-candidate-unselected">选择上方方案，查看完整文案。</div>}
                <footer className="lh-result-footer"><div>{!candidate && <strong>选择一份文案继续</strong>}<p>选用后进入改写，候选原文和本批结果都会保留。</p></div><button type="button" className="primary" disabled={disabled || !candidate} onClick={() => candidate && void adopt(candidate)}>{busy === "adopt" ? "正在保存…" : "使用此文案 →"}</button></footer>
              </>}
            </div>}
          </>}
        </section>;

  const content = <div className={`lh-page${referenceLayout ? " lh-reference" : ""}`} data-learning-tab={f.tab} data-workspace-stage={stage}>
    {!referenceLayout && <><header className="lh-heading"><div><h1>{stage === "rewrite" ? "改写文案" : "学习对标"}</h1><p>{stage === "rewrite" ? "核对来源、修改口播稿，再确认使用" : "选择创作起点，把资料变成自己的口播稿"}</p></div>
      <button type="button" className="secondary" onClick={() => { setHistoryOpen(true); void refreshMetadata(); }}>生成记录{runs.length > 0 && <span className="lh-count">{runs.length}</span>}</button></header>
    <div className="lh-flow" aria-label="当前工作阶段"><button type="button" className={stage === "learning" ? "current" : ""} onClick={() => setStage("learning")}><span>01</span>内容来源</button><span className="lh-flow-line"/><button type="button" className={stage === "rewrite" ? "current" : ""} disabled={copyStep.current !== "rewrite" && !intent} onClick={() => setStage("rewrite")}><span>02</span>改写文案</button><span className="lh-flow-line"/><span className="lh-flow-later"><span>03</span>配音与数字人</span></div></>}
    {referenceLayout && workflowStep <= 2 && <VideoAspectChoice label="成片比例" value={f.projectAspects?.[aspectProject]} disabled={manualSaving || copyMeta.busy || Boolean(workflowExecution.execution && workflowExecution.execution.control_mode !== "manual")} onChange={chooseStartingAspect} />}
    <div className="workflow-source-toolbar" hidden={stage !== "learning"}>
    {stage === "learning" && <div className="manual-start-options" role="group" aria-label="选择创作起点">
      {workflowSources.map(({ manual: mode, stepLabel }) =>
        <button key={mode} type="button" aria-pressed={mode === "reference" ? !manualStart && f.tab === "extract" : f.startMode === mode}
          disabled={manualSaving || copyMeta.busy}
          onClick={() => mode === "reference" ? selectTab("extract") :
            form.update(previous => ({ ...previous, tab: "extract", startMode: mode }))}>{stepLabel}</button>)}
    </div>}
    {stage === "learning" && !manualStart && <details className="lh-more-creation" open={f.tab !== "extract"}><summary>更多创作方式</summary><nav className="lh-tabs" aria-label="学习对标方式">{(["brain", "topics", "marketing"] as Tab[]).map(tab => <button key={tab} type="button" aria-current={f.tab === tab ? "page" : undefined} className={f.tab === tab ? "selected" : ""} onClick={() => selectTab(tab)}>{tab === "brain" ? "账号学习" : tabNames[tab]}</button>)}</nav></details>}
    </div>
    {importing && active && !workflowBoard && !automationSetup && (f.startMode === "article"
      ? <div className="article-manual"><ArticleSourcePicker key={userId} onState={setManualState} onBusyChange={setManualSaving}
          restoreId={lastArticle.current && lastArticle.current.projectId === f.productionProjectId ? lastArticle.current.articleId : undefined}
          onOpenScript={openScriptProject} onAuthError={onAuthError} onImported={() => {}} /></div>
      : <SavedScriptSource key={userId} onState={setManualState} onBusyChange={setManualSaving}
          onOpen={openScriptProject} onAuthError={onAuthError} />)}
    {manualStart && f.startMode === "manual" && <ManualScriptStart userId={userId} showContinue={!referenceLayout} onState={setManualState}
      onAuthError={onAuthError} onBusyChange={setManualSaving} onSaved={project => openScriptProject(project.id)} />}
    {error && (!referenceLayout || !resultOpen) && <div className="lh-alert error" role="alert">{error}<button type="button" onClick={() => setError("")} aria-label="关闭错误提示">×</button></div>}
    {notice && <div className="lh-alert" role="status">{notice}</div>}
    {readError && <div className="lh-alert error" role="alert">部分资料读取失败。<button type="button" onClick={() => void refreshMetadata()}>重新读取</button></div>}
    {form.status.state === "error" || conflict ? <div className="lh-alert error" role="alert">{form.status.message}<button type="button" onClick={() => void confirm({ title: "重新读取已保存的输入？", message: "当前窗口未保存的修改将被替换，请先复制需要保留的文字。", confirmLabel: "重新读取", cancelLabel: "继续编辑" }).then(ok => { if (ok) form.reload(); })}>重新读取本机草稿</button></div> : null}
    <div className="lh-copy-workspace" hidden={!copyVisible}><VideoCopyStudio onProjectCreated={id => form.update(previous => ({...previous,projectAspects:bindAspectToProject(previous,id,"new-draft")}))} active={active && workflowStep <= 2 && !manualStart} userId={userId} onAuthError={onAuthError} onCreateVideo={enterProduction} onOpenMediaSettings={props.onOpenMediaSettings} onWorkDirectory={props.onWorkDirectory} onOpenProfile={props.onOpenProfile} embedded intent={intent}
      referenceLayout={referenceLayout} onWorkflowChange={receiveCopyWorkflow}
      viewStep={stage === "rewrite" ? "rewrite" : "extract"}
      onIntentHandled={token => void handleCopyIntent(token)}
      onStepChange={step => { copyStep.current = step; form.update(previous => ({ ...previous, ...(step === "extract" ? { tab: "extract" as const } : {}), copyAvailable: step === "rewrite", workspaceStage: step === "rewrite" ? "rewrite" : "learning", workflowStep: step === "rewrite" ? 2 : 1 })); setStageState(step === "rewrite" ? "rewrite" : "learning"); setWorkflowStep(step === "rewrite" ? 2 : 1); }}
      onBackToLearning={() => setStage("learning")} /></div>
    {!copyVisible && !manualStart && <>
      {activeOther && <div className="lh-alert" role="status">另一个{kindNames[activeOther.kind]}任务正在处理，完成后可开始新任务。<button type="button" onClick={() => { change("tab", activeOther.kind === "marketing" ? "marketing" : activeOther.brain_id ? "brain" : "topics"); form.update(previous => ({ ...previous, selectedRuns: { ...previous.selectedRuns, [activeOther.kind === "marketing" ? "marketing" : activeOther.brain_id ? "brain" : "topics"]: activeOther.id } })); }}>查看任务</button></div>}
      <div className={`lh-workspace ${f.tab === "brain" ? "lh-brain-workspace" : ""}`}>
        <section className="lh-input-pane">
          {(!referenceLayout || f.tab === "brain") && <div className="lh-pane-heading"><div>{!referenceLayout && <span className="lh-kicker">{f.tab === "topics" ? "选题方向" : f.tab === "marketing" ? "产品资料" : "对标账号"}</span>}<h2>{referenceLayout ? f.brainId ? "账号学习资料" : "添加对标账号" : f.tab === "topics" ? "让选题贴近你的业务" : f.tab === "marketing" ? "把真实卖点讲清楚" : f.brainId ? "账号学习资料" : "添加学习账号"}</h2></div>{f.tab === "brain" && (!referenceLayout || f.brainId) && <button type="button" className="lh-text-button" disabled={disabled} onClick={() => void newBrain()}>新账号</button>}</div>}
          <div className="lh-form-body">
            {f.tab === "topics" && <form className="lh-topics-form" onSubmit={event => { event.preventDefault(); void execute("topics", () => submitRun({ kind: "topics", inputs: topicInputs() })); }}>
              <div className="lh-form-fields">
              <Field label="行业或产品" required><input id="lh-topic-industry" required maxLength={500} value={f.industry} onChange={event => change("industry", event.target.value)} placeholder="例如：旧房改造、企业 AI 培训" /></Field>
              <Field label="人设方向">{referenceLayout ? <><input list="lh-persona-directions" maxLength={500} value={f.personaDirection} onChange={event => change("personaDirection", event.target.value)} /><datalist id="lh-persona-directions"><option value="通用个人 IP" /></datalist></> : <input maxLength={500} value={f.personaDirection} onChange={event => change("personaDirection", event.target.value)} placeholder="例如：实用经验分享者" />}</Field>
              <Field label="目标人群"><input maxLength={1000} value={f.audience} onChange={event => change("audience", event.target.value)} placeholder="你希望谁看到这条内容" /></Field>
              <Field label="我的人设" hint={`${f.persona.length} / 500${referenceLayout ? "" : " · 经历、擅长的事和表达习惯"}`}><textarea maxLength={500} rows={5} value={f.persona} onChange={event => change("persona", event.target.value)} placeholder="介绍你自己，让选题带着你的视角。" /></Field>
              </div>
              <div className="lh-form-actions">{referenceLayout && (currentRun || runLoading) && <button type="button" className="lh-text-button" onClick={() => setResultOpen(true)}>查看本批结果</button>}<button type="submit" className="primary lh-submit" disabled={disabled || running(currentRun) || Boolean(activeOther) || !f.industry.trim()}>{referenceLayout && <img src={new URL("./reference-clone/icons/lightbulb.svg", import.meta.url).href} alt="" />}{busy === "topics" ? "正在提交…" : referenceLayout ? "生成爆款选题" : "生成 5 个选题"}{!referenceLayout && <span aria-hidden="true">↗</span>}</button></div>
              {!referenceLayout && <p className="lh-form-note">每个选题包含开头钩子和人设角度，选中后再生成文案。</p>}
            </form>}
            {f.tab === "marketing" && <form className="lh-marketing-form" onSubmit={event => { event.preventDefault(); void execute("marketing", () => submitRun({ kind: "marketing", inputs: marketingInputs() })); }}>
              <div className="lh-form-fields">
              <Field label="写作模板"><select value={f.templateId} disabled={!templates.length} onChange={event => change("templateId", event.target.value)}>{!templates.length && <option value="general">正在读取模板…</option>}{templates.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></Field>
              {referenceLayout && <Field label="字数限制"><select value={f.targetWords} onChange={event => change("targetWords", Number(event.target.value))}>{[200, 300, 500, 800].map(value => <option value={value} key={value}>{value}字</option>)}</select></Field>}
              <Field label={referenceLayout ? "产品名称" : "产品或服务"} required><input id="lh-marketing-product" required maxLength={500} value={f.product} onChange={event => change("product", event.target.value)} placeholder={referenceLayout ? "请输入产品名称" : "这次想介绍什么"} /></Field>
              <Field label="适用人群"><input maxLength={1000} value={f.marketingAudience} onChange={event => change("marketingAudience", event.target.value)} placeholder="产品适合哪些人" /></Field>
              <Field label="产品卖点"><textarea maxLength={3000} rows={3} value={f.sellingPoints} onChange={event => change("sellingPoints", event.target.value)} placeholder="填写能够核实的特点、体验或案例" /></Field>
              <Field label="人设内容" hint={referenceLayout ? undefined : `${f.marketingPersona.length} / 500`}><textarea maxLength={500} rows={2} value={f.marketingPersona} onChange={event => change("marketingPersona", event.target.value)} placeholder="以什么身份介绍这款产品" /></Field>
              <Field label="优惠活动"><input maxLength={2000} value={f.offer} onChange={event => change("offer", event.target.value)} placeholder="可留空，不会替你编造优惠" /></Field>
              {!referenceLayout && <div className="lh-field"><span>目标字数</span><Words value={f.targetWords} onChange={value => change("targetWords", value)} /></div>}
              </div>
              <div className="lh-form-actions">{referenceLayout && (currentRun || runLoading) && <button type="button" className="lh-text-button" onClick={() => setResultOpen(true)}>查看本批结果</button>}<button type="submit" className="primary lh-submit" disabled={disabled || running(currentRun) || Boolean(activeOther) || !f.product.trim() || !metadataReady}>{referenceLayout && <img src={new URL("./reference-clone/icons/pencil.svg", import.meta.url).href} alt="" />}{busy === "marketing" ? "正在提交…" : referenceLayout ? "创作文案" : "创作 3 份文案"}{!referenceLayout && <span aria-hidden="true">↗</span>}</button></div>
            </form>}
            {f.tab === "brain" && <>
              {brainConflict && <div className="lh-alert error">账号资料已有新版本。当前修改仍保留，请核对后重新载入。<button type="button" onClick={() => selectedBrain && void openBrain(selectedBrain)}>载入最新资料</button></div>}
              {referenceLayout ? <p className="lh-brain-intro">输入公开主页链接，账号名称会自动识别。</p> : brainNameField}
              <Field label={referenceLayout ? "对标账号主页" : "账号主页"} hint={referenceLayout ? undefined : "支持公开抖音账号主页；也可留空后补充实际样本。"}><input id="lh-brain-url" type="url" maxLength={2000} value={f.homepage} onChange={event => change("homepage", event.target.value)} placeholder="https://www.douyin.com/user/…" /></Field>
              <p className="lh-form-note">自动读取主页作品需要平台允许访问。<button type="button" className="lh-text-button" disabled={disabled || !f.homepage.trim()} onClick={() => void execute("browser", async () => { const result = await learningApi.openBrowser(f.homepage.trim()); if (alive.current) setNotice(result.message); })}>在专用浏览器登录抖音</button></p>
              {referenceLayout && <span className="lh-mode-label">学习模式</span>}
              <div className="lh-mode-options" role="group" aria-label="学习深度">{(["shallow", "deep"] as const).map(mode => <button key={mode} type="button" className={f.mode === mode ? "selected" : ""} aria-pressed={f.mode === mode} onClick={() => change("mode", mode)}><strong>{mode === "shallow" ? "浅度学习" : "深度学习"}</strong><small>{mode === "shallow" ? "选题与发布文案 · 目标 3 个样本" : "口播结构与表达 · 目标 5 个样本"}</small></button>)}</div>
              {f.mode === "deep" && <AsrSetup active={active && !authStopped.current} onAuthError={onAuthError} purpose="brain" onSettings={props.onOpenMediaSettings} onWorkDirectory={props.onWorkDirectory} />}
              {selectedBrain?.name_source === "pending" && selectedBrain.homepage_url === f.homepage.trim() && <p className="lh-form-note" role="status">账号名称待识别，可选填备注；主页已保存，学习仍可继续。</p>}
              <div className="lh-brain-extras">{referenceLayout && <button type="button" className="lh-text-button" aria-expanded={brainDetailsOpen} aria-controls="lh-brain-extra-fields" onClick={() => setBrainDetailsOpen(previous => !previous)}>{f.brainName ? `档案名称：${f.brainName}` : f.homepage.trim() ? "自定义名称（选填）" : "账号名称"} · 补充样本</button>}<div id="lh-brain-extra-fields" hidden={referenceLayout && !brainDetailsOpen}>{referenceLayout && brainNameField}
              <details className="lh-samples-editor" open={f.samples.length > 0 || undefined}><summary>补充代表作品或原文 <span>{f.samples.length} 个</span></summary>
                <p>主页无法读取时，可以添加代表作品。结果会说明分析了哪些作品。</p>
                <div className="lh-sample-kind" role="group" aria-label="补充样本方式">{([['link', '作品链接'], ['video_text', '已提取原文'], ['user_text', '手动文字']] as const).map(([kind, name]) => <button type="button" key={kind} className={sampleKind === kind ? "selected" : ""} onClick={() => { setSampleKind(kind); if (kind === "video_text") void loadSources(); }}>{name}</button>)}</div>
                {sampleKind === "link" && <textarea aria-label="作品链接，每行一个" rows={3} value={f.sampleLinks} onChange={event => change("sampleLinks", event.target.value)} placeholder="每行一个公开作品地址" />}
                {sampleKind === "user_text" && <><input aria-label="样本名称" maxLength={200} value={f.sampleTitle} onChange={event => change("sampleTitle", event.target.value)} placeholder="样本名称" /><textarea aria-label="样本原文" rows={4} maxLength={30000} value={f.sampleText} onChange={event => change("sampleText", event.target.value)} placeholder="粘贴作品文字或完整口播原文，至少 40 字" /><input aria-label="样本来源地址" value={f.sampleUrl} onChange={event => change("sampleUrl", event.target.value)} placeholder="来源地址（可选）" /><label className="lh-spoken-complete"><input type="checkbox" checked={f.sampleSpokenComplete === true} onChange={event => change("sampleSpokenComplete", event.target.checked)} /><span><strong>我确认这是完整口播原文</strong><small>不是节选或发布文案；只有掌握整段口播内容时才勾选。</small></span></label></>}
                {sampleKind === "video_text" && <><select aria-label="已提取视频任务" disabled={sourceLoading} value={sourceDetail?.project.id || ""} onChange={event => void selectSource(event.target.value)}><option value="">{sourceLoading ? "正在读取…" : "选择提取任务"}</option>{sourceProjects.map(item => <option key={item.id} value={item.id}>{item.product || `提取任务 ${item.id.slice(0, 8)}`} · {formatTime(item.updated_at)}</option>)}</select>{sourceDetail && <select aria-label="样本原文版本" value={sampleTextId} onChange={event => setSampleTextId(event.target.value)}><option value="">选择文字版本</option>{sourceTexts.map(text => <option key={text.id} value={text.id}>{text.kind === "transcript" ? "口播转写" : text.kind === "user_correction" ? "校正版" : "发布文案"} · v{text.version} · {text.text.length} 字</option>)}</select>}{!sourceLoading && !sourceProjects.length && <p>还没有已提取的原文，可先使用「提取文案」。</p>}</>}
                <button type="button" className="secondary" disabled={disabled || sourceLoading} onClick={addSamples}>加入样本</button>
                <ol className="lh-added-samples">{f.samples.map((sample, index) => <li key={`${index}:${sample.kind}`} className={sample.kind === "user_text" ? "lh-added-sample-text" : undefined}>
                  <span className="lh-added-sample-title">{sample.kind === "link" ? sample.url : sample.kind === "user_text" ? <>{sample.title}<small>{sample.spoken_complete === true ? "用户确认完整口播原文" : "普通文字 · 未声明完整口播"}</small></> : `已保存原文 · ${sample.text_id.slice(0, 8)}`}</span>
                  <button type="button" aria-label={`移除样本 ${index + 1}`} disabled={disabled} onClick={() => change("samples", f.samples.filter((_, i) => i !== index))}>×</button>
                  {sample.kind === "user_text" && <label className="lh-added-sample-confirmation"><input type="checkbox" checked={sample.spoken_complete === true} disabled={disabled} aria-label={`确认「${sample.title}」是完整口播原文，不是节选或发布文案`} onChange={event => confirmSampleSpokenComplete(index, event.target.checked)} /><span>我确认这是完整口播原文，不是节选或发布文案</span></label>}
                </li>)}</ol>
                {f.samples.some(sample => sample.kind === "user_text") && <p className="lh-sample-save-hint">声明修改后，点击下方保存或学习按钮才会写入账号档案。</p>}
              </details>
              </div></div>
              <div className="lh-brain-actions">{f.brainId && <button type="button" className="secondary" disabled={disabled || brainConflict || running(currentRun)} onClick={() => void execute("save-brain", () => saveBrain(false))}>保存资料</button>}<button type="button" className="primary" disabled={disabled || brainConflict || running(currentRun) || Boolean(activeOther) || (!f.homepage.trim() && !f.samples.length)} onClick={() => void execute("brain", () => saveBrain(true))}>{busy === "brain" ? "正在提交…" : f.brainId ? "保存并重新学习" : "添加并学习"}</button></div>
              {!referenceLayout && <><p className="lh-form-note">这是外部账号学习档案，不会覆盖「我的 IP」。</p>{brainLibrary}</>}
            </>}
          </div>
        </section>
        {referenceLayout && f.tab === "brain" && brainLibrary}
        {!referenceLayout && resultPane}
      </div>
      <div className="lh-save-state"><span>{form.status.state === "saved" || form.status.state === "restored" ? "输入已保存在本机" : "填写后自动保留输入"}</span><span>生成结果仅在任务保存成功后显示</span></div>
    </>}
    {referenceLayout && <dialog ref={resultDialog} className="lh-reference-results" aria-label={f.tab === "brain" ? "IP选题分析" : f.tab === "marketing" ? "自由创作文案" : "爆款选题"} onClose={() => setResultOpen(false)} onCancel={() => setResultOpen(false)}>
      <button type="button" className="lh-result-close" onClick={() => setResultOpen(false)}>关闭</button>
      {error && <div className="lh-alert error" role="alert">{error}<button type="button" onClick={() => setError("")} aria-label="关闭错误提示">×</button></div>}
      {resultPane}
    </dialog>}
    {historyOpen && <div className="lh-drawer-backdrop" onMouseDown={event => { if (event.target === event.currentTarget) setHistoryOpen(false); }}><aside className="lh-drawer" role="dialog" aria-modal="true" aria-labelledby="lh-history-title"><header><div><span className="lh-kicker">学习对标</span><h2 id="lh-history-title">生成记录</h2></div><button type="button" className="secondary" onClick={() => setHistoryOpen(false)}>关闭</button></header><p className="lh-form-note">换一批、重新尝试和候选生成各自保留一条记录。</p>{!runs.length ? <p>还没有生成记录。</p> : <div className="lh-history-list">{runs.map(run => <button key={run.id} data-learning-run-id={run.id} type="button" className={run.id === currentRun?.id ? "selected" : ""} onClick={() => { const tab: Tab = run.kind === "marketing" ? "marketing" : run.brain_id ? "brain" : "topics"; form.update(previous => ({ ...previous, tab, selectedRuns: { ...previous.selectedRuns, [tab]: run.id } })); setStage("learning"); setHistoryOpen(false); setResultOpen(true); }}><div><strong>{run.inputs.product_name || run.inputs.industry || brains.find(brain => brain.id === run.brain_id)?.name || kindNames[run.kind]}</strong><span className={`lh-status ${run.status}`}>{statusNames[run.status]}</span></div><small>{kindNames[run.kind]} · {formatTime(run.created_at)}</small></button>)}</div>}
      {historyError && <p className="lh-alert error" role="alert">{historyError} 已加载的记录仍保留。</p>}
      {historyCursor !== null && <button type="button" className="secondary" disabled={historyLoading} onClick={() => void loadOlderHistory()}>{historyLoading ? "正在读取更早记录…" : historyError ? "重试读取更早记录" : "加载更早记录"}</button>}
    </aside></div>}
  </div>;
  if (!referenceLayout) return content;
  const productionProjectId = f.productionProjectId || copyMeta.projectId;
  const hasSavedCurrentScript = Boolean(f.productionProjectId && copyMeta.projectId === f.productionProjectId);
  const disabledSteps: Partial<Record<ReferenceStep,string>> = { ...(stage === "learning" && !canAdvance && (importing || !hasSavedCurrentScript) && workflowStep <= 2 ? { 2: importing ? manualState.statusText : manualStart ? "先保存我的稿件" : copyVisible ? "先提取并确认原文" : "先选择并采用一份候选文案" } : {}) };
  for (const step of [3,4,5,6,7] as ReferenceStep[]) {
    const allowed = workflowStep >= 3 ? productionState.unlockedSteps?.includes(step) || step === workflowStep : !manualStart && step === 3 && copyMeta.step === "rewrite" && copyMeta.canNext && !copyMeta.busy;
    if (!allowed) disabledSteps[step] = step === 3 ? "先确认当前口播稿" : "先完成并选择上一步的结果";
  }
  const visibleIdentity = workflowStep >= 3 ? detailIdentity?.projectId === productionProjectId ? detailIdentity : null
    : workflowExecution.execution?.project_id === productionProjectId ? workflowTaskIdentity(workflowExecution.execution) : null;
  const visibleCard = openedCard?.projectId === productionProjectId && (!visibleIdentity || openedCard.id === visibleIdentity.id) ? openedCard : null;
  const draftTitle = workflowStep === 2 && copyMeta.projectId === productionProjectId ? copyMeta.articleTitle : undefined;
  const taskHeading = <div className="workflow-task-context"><strong>{visibleCard?.title || visibleIdentity?.title || draftTitle || '正在读取任务…'}</strong><div>{(visibleIdentity?.number || visibleCard?.number) && <TaskNumber label="任务编号" value={visibleIdentity?.number || visibleCard!.number} />}<span className="workflow-task-state">{visibleIdentity ? workflowStatus(visibleIdentity.status) : draftTitle ? copyMeta.statusText : '正在读取进度…'}</span></div></div>;
  return <ReferenceWorkflowShell activeEntry="workflow" step={workflowStep} taskHeading={taskHeading}
    setupMode={automationSetup || workflowBoard} preserveContentScroll={Boolean(executionLocation?.child_id || executionLocation?.job_id || executionLocation?.segment_id)}
    sharedChrome={props.sharedChrome} onBack={props.onBack} onOverview={showWorkflowOverview}
    userLabel={props.userLabel} artifact={workflowStep >= 3 ? productionState.artifact : workflowArtifact}
    statusText={workflowStep >= 3 ? productionState.statusText : manualStart ? manualState.statusText : copyVisible ? copyMeta.statusText : running(currentRun) ? "生成中" : candidate ? "待选用" : "未确认"}
    headerActions={<><button type="button" className="lh-header-action" onClick={showWorkflowOverview}>任务总览</button>{workflowStep >= 3 ? <button type="button" className="lh-header-action" onClick={() => setProductionHistoryRequest(value => value + 1)}>任务记录</button> : <>{copyVisible && <button type="button" className="lh-header-action" onClick={() => copyActions.current?.openHistory()}>任务记录</button>}<button type="button" className="lh-header-action" onClick={() => { setHistoryOpen(true); void refreshMetadata(); }}>生成记录</button></>}{props.onLogout && <button type="button" className="lh-header-action" onClick={props.onLogout}>退出登录</button>}</>}
    disabledSteps={disabledSteps}
    onEntryChange={entry => { if (entry === "tasks") { if (workflowStep >= 3) setProductionHistoryRequest(value => value + 1); else if (copyVisible) copyActions.current?.openHistory(); else { setHistoryOpen(true); void refreshMetadata(); } } else props.onEntryChange?.(entry); }}
    onStepChange={changeWorkflowStep} onStartNewTask={() => { setArrangementNotice(null); setWorkflowBoard(false); setAutomationSetup(true); }}
    onPrevious={() => workflowStep > 3 ? setProductionStep((workflowStep - 1) as ProductionStep) : workflowStep === 3 ? setStage("rewrite") : setStage("learning")} previousDisabled={automationSetup || workflowStep === 1 || (workflowStep <= 2 && copyMeta.busy)}
    onNext={advanceWorkflow} nextDisabled={automationSetup || (workflowStep >= 3 ? workflowStep === 7 || !productionState.canNext || productionState.busy : !canAdvance || disabled)}
    nextLabel={workflowStep === 7 ? "请在发布区确认" : workflowStep === 6 ? visibleIdentity?.completed && visibleIdentity.generationOnly ? "准备发布（可选）" : productionState.nextLabel || "下一步" : manualStart ? manualSaving ? "正在保存稿件…" : "下一步：确认正文" : workflowStep === 1 ? "下一步：改写文案" : workflowStep === 2 ? "下一步：生成声音" : "下一步"}>
    <div className="workflow-board-host" hidden={!workflowBoard || automationSetup}><WorkflowWorkspace key={props.overviewRequest} userId={userId} active={active && workflowBoard && !automationSetup} notice={arrangementNotice} onDismissNotice={()=>setArrangementNotice(null)} onAuthError={onAuthError} onCreate={()=>{setArrangementNotice(null);setWorkflowBoard(false);setAutomationSetup(true);}} onOpen={(target,card)=>{if(card)setOpenedCard({id:card.id,projectId:card.project_id,title:card.title,number:card.business_number||card.id});openExecutionTarget(target);}} onContent={props.onOpenWorkflowContent} /></div>
    {automationSetup && <WorkflowAutomationSetup onOpenProfile={props.onOpenProfile} userId={userId} active={active && automationSetup} onAuthError={onAuthError} onClose={showWorkflowOverview} onSettings={props.onOpenMediaSettings} onPublishingSettings={props.onEntryChange ? () => props.onEntryChange?.("accounts") : undefined} key={userId} onManual={aspect => { void startNewTask(aspect); }} onArranged={showArrangement} onStarted={result => showArrangement({ids:[result.run.id],count:1})} />}
    <div className="learning-workflow-content" hidden={workflowStep > 2 || automationSetup || workflowBoard}>{workflowExecution.execution && <WorkflowExecutionProgress active={active} compact={workflowExecution.execution.control_mode === "manual"} execution={workflowExecution.execution} onNavigate={openExecutionTarget} onAuthError={onAuthError} onUpdated={workflowExecution.setExecution} focusChildId={executionLocation?.child_id} focusStep={executionLocation?.step} />}<fieldset disabled={Boolean(f.productionProjectId && (!workflowExecution.resolved || workflowExecution.error || workflowExecution.execution?.control_mode === "automatic" && !workflowExecution.execution.goal_completed && !["completed", "cancelled", "stale"].includes(workflowExecution.execution.status)))} style={{ border: 0, margin: 0, padding: 0, minWidth: 0 }}>{content}</fieldset></div>
    {productionProjectId && <div className="production-workflow-content" hidden={workflowStep <= 2 || automationSetup || workflowBoard}><ProductionStudio taskAspect={f.projectAspects?.[productionProjectId]} onTaskAspect={a => rememberAspect(productionProjectId,a)} onTaskIdentity={setDetailIdentity} onNavigateTask={openExecutionTarget} executionLocation={executionLocation} key={`${userId}:${productionProjectId}`} projectId={productionProjectId} userId={userId} active={active && workflowStep >= 3 && !automationSetup && !workflowBoard} step={(workflowStep >= 3 ? workflowStep : 3) as ProductionStep} historyRequest={productionHistoryRequest} onStepChange={setProductionStep} onState={receiveProductionState} onAuthError={onAuthError} onOpenSettings={props.onOpenMediaSettings} onOpenPublishSettings={() => props.onEntryChange?.("accounts")} onPublishVideo={props.onPublishVideo}/></div>}
  </ReferenceWorkflowShell>;
}
