import {useFeedback} from "./LeadReview";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import MediaPreview from "./MediaPreview";
import TaskNumber from "./TaskNumber";
import WorkflowCardPreview from "./WorkflowCardPreview";
import "./workflow-workspace.css";
import { useCallback, useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError } from "./api";
import MediaDialog from "./MediaDialog";
import ContentCoverViewer, { type CoverPreviewImage } from "./ContentCoverViewer";
import ContentVideoImport from "./ContentVideoImport";
import EpisodeReviews,{type EpisodeTarget} from "./EpisodeReviews";
import AccountAnalytics from "./AccountAnalytics";
import WorkflowExecutionProgress, { useWorkflowExecution } from "./WorkflowExecutionProgress";
import { workflowStatus } from "./workflow-execution-api";
import type { TaskTarget } from "./task-records";
import { contentCenterApi as service, metricNames, type ContentDetail, type ContentItem, type ContentList,
  type ContentMetrics, type ContentPublication, type ContentReview, type ContentStage, type ContentVersion, type MetricKey, type ReviewSummary } from "./content-center-api";
import "./content-center.css";

export interface ContentCenterProps {
  onAcquire?: (source: ContentPublication) => void;
  workflowReference?: { token: string; number: string } | null;
  accountAnalyticsIntent?: { accountId: string; token: string } | null;
  onManagePlatformAccounts: () => void;
  onNavigateTask?: (target: TaskTarget) => void;
  onPrepareContent?: (id: string) => void;
  userId: string; active?: boolean; onAuthError: (error: unknown) => void;
  onOpenPublish: (mediaJobId: string, title: string, body: string, coverUrl?: string | null, tags?: string[]) => void;
  onOpenCreation: (creationId: string) => void; onOpenLegacyWorkspace: () => void;
}
type Tab = "library" | "monitor" | "analytics" | "reviews";
type DetailTab = "content" | "publications" | "metrics" | "comments" | "progress";
type CoverContent = Pick<ContentItem, "title" | "body" | "source" | "stage" | "publication_count" | "cover_url" | "covers">;
type Editor = { title: string; format: "article" | "script"; topic: string; direction: string; body: string; tags: string; stage: ContentStage };
const sourceNames: Record<string, string> = { workbench: "工作台制作", imported: "本机导入", ledger: "已有台账", manual: "文字创作" };
const stageNames: Record<ContentStage, string> = { draft: "草稿", ready: "待发布", published: "已发布", archived: "已归档" };
const platformNames: Record<string, string> = { douyin: "抖音", wxSph: "视频号", xhs: "小红书", bilibili: "哔哩哔哩", KWAI: "快手", kuaishou: "快手", other: "其他平台" };
const dimensionNames: Record<string, string> = { topic: "选题优化", direction: "内容方向", title: "标题优化", cover: "封面优化", video: "视频表达", body: "文案优化", tags: "标签优化", data: "数据回收", structure: "内容档案", measurement: "观察计划", comment: "评论选题" };
const metricKeys = Object.keys(metricNames) as MetricKey[];
const emptyMetrics = (): ContentMetrics => ({ play_count: null, like_count: null, comment_count: null, collect_count: null, share_count: null, follower_count: null });
const makeEditor = (item?: ContentItem): Editor => ({ title: item?.title || "", format: item?.format === "article" ? "article" : "script", topic: item?.topic || "", direction: item?.direction || "", body: item?.body || "", tags: item?.tags.join("，") || "", stage: item?.stage || "draft" });
const tagsFrom = (value: string) => Array.from(new Set(value.split(/[,，、\n]/).map(tag => tag.trim().replace(/^#/, "")).filter(Boolean)));
const timeText = (value?: string | null) => value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "未记录";
const countText = (value: number | null | undefined) => value == null ? "—" : value.toLocaleString("zh-CN");
const localInputTime = () => { const now = new Date(); return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16); };
const dateString = (date: Date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
function reviewDates(period: "weekly" | "monthly") {
  const end = new Date(); const start = new Date(end);
  if (period === "weekly") start.setDate(start.getDate() - 6); else start.setDate(1);
  return { start: dateString(start), end: dateString(end) };
}
function safeLink(value?: string | null) {
  if (!value) return undefined;
  try { const url = new URL(value, window.location.origin); return ["http:", "https:"].includes(url.protocol) ? url.href : undefined; } catch { return undefined; }
}
function submit(event: FormEvent, action: () => Promise<void>) { event.preventDefault(); void action(); }
function mediaVersions(versions: ContentVersion[]) {
  const ids = new Set<string>();
  return [...versions].sort((a, b) => b.number - a.number).filter(version => {
    if (!version.media_job_id || ids.has(version.media_job_id)) return false;
    ids.add(version.media_job_id); return true;
  });
}
function Help({ children }: { children: ReactNode }) { return <p className="cc-help">{children}</p>; }
function Cover({ item }: { item: Pick<ContentItem, "title" | "cover_url" | "format" | "workflow_preview"> }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => setFailed(false), [item.cover_url]);
  if (item.workflow_preview) return <div className="cc-cover cc-workflow-preview"><WorkflowCardPreview preview={item.workflow_preview} fallbackUrl={item.cover_url} title={item.title} /></div>;
  return <div className="cc-cover">{item.cover_url && !failed ? <img src={item.cover_url} alt={`${item.title}的封面`} loading="lazy" onError={() => setFailed(true)} /> : <><span aria-hidden="true">{item.format === "video" ? "▷" : "≡"}</span><small>{item.format === "video" ? "视频内容" : "文字内容"}</small></>}</div>;
}
function Metrics({ metrics }: { metrics: ContentMetrics | null | undefined }) {
  return <dl className="cc-metrics">{metricKeys.map(key => <div key={key}><dt>{metricNames[key]}</dt><dd>{countText(metrics?.[key])}</dd></div>)}</dl>;
}
function EditFields({ value, onChange, includeFormat = false }: { value: Editor; onChange: (editor: Editor) => void; includeFormat?: boolean }) {
  const change = (key: keyof Editor, text: string) => onChange({ ...value, [key]: text });
  return <><label>标题<input required maxLength={180} value={value.title} onChange={e => change("title", e.target.value)} placeholder="给这条原创内容一个清晰的标题" /></label>
    <details className="cc-archive-fields"><summary>归档信息（选填）</summary><p className="cc-help">主题用于分类与复盘，不作为发布标题。</p><div className="cc-form-row"><label>主题<input maxLength={120} value={value.topic} onChange={e => change("topic", e.target.value)} placeholder="例如：新手口播" /></label><label>内容方向<input maxLength={120} value={value.direction} onChange={e => change("direction", e.target.value)} placeholder="例如：实用教程" /></label></div></details>
    {includeFormat && <label>内容类型<select value={value.format} onChange={e => change("format", e.target.value)}><option value="script">视频口播稿</option><option value="article">图文文稿</option></select></label>}
    <label>{includeFormat ? "正文 / 口播稿" : "视频简介 / 发布正文"}<textarea rows={5} maxLength={50000} value={value.body} onChange={e => change("body", e.target.value)} placeholder={includeFormat ? "输入正文或口播稿" : "发布时展示给观众的内容介绍"} /></label>
    <label>标签<input maxLength={1000} value={value.tags} onChange={e => change("tags", e.target.value)} placeholder="多个标签用逗号分隔" /></label></>;
}

export default function ContentCenter({ onAcquire, workflowReference, accountAnalyticsIntent, onManagePlatformAccounts, userId, active = true, onAuthError, onOpenPublish, onOpenCreation, onOpenLegacyWorkspace, onPrepareContent, onNavigateTask }: ContentCenterProps) {
  const [tab, setTab] = useState<Tab>("library");
  const [reviewMode,setReviewMode]=useState<"period"|"episode">("episode");
  const [episodeTarget,setEpisodeTarget]=useState<EpisodeTarget|null>(null);
  const [analyticsAccountId,setAnalyticsAccountId] = useState("");
  const openedAnalyticsIntent = useRef("");
  useEffect(()=>{
    if(!active || !accountAnalyticsIntent || accountAnalyticsIntent.token===openedAnalyticsIntent.current)return;
    openedAnalyticsIntent.current=accountAnalyticsIntent.token;
    setAnalyticsAccountId(accountAnalyticsIntent.accountId);
    setTab("analytics");
  },[active,accountAnalyticsIntent]);
  const [q, setQ] = useState(""); const [query, setQuery] = useState("");
  const [stage, setStage] = useState(""); const [source, setSource] = useState(""); const [offset, setOffset] = useState(0);
  const [view, setView] = useState<"cards" | "list">("cards");
  const [coverPreview, setCoverPreview] = useState<{ owner: string; images: CoverPreviewImage[]; initialUrl: string } | null>(null);
  useEffect(() => setCoverPreview(null), [userId, active]);
  const [list, setList] = useState<ContentList | null>(null); const [listLoading, setListLoading] = useState(false); const [listError, setListError] = useScopedError();
  const [monitorDetails, setMonitorDetails] = useState<Record<string, ContentDetail>>({}); const [monitorLoading, setMonitorLoading] = useState(false); const [monitorError, setMonitorError] = useScopedError();
  const leadFeedback=useFeedback(active && !!onAcquire);
  const [selectedId, setSelectedId] = useState<string | null>(null); const [detail, setDetail] = useState<ContentDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false); const [detailTab, setDetailTab] = useState<DetailTab>("content");
  const progress = useWorkflowExecution(detail?.item.execution?.project_id, active && Boolean(selectedId) && detailTab === "progress", onAuthError);
  const [publishCoverKind, setPublishCoverKind] = useState<"portrait" | "landscape">("portrait");
  const [editor, setEditor] = useState<Editor>(makeEditor()); const [mediaSelection, setMediaSelection] = useState("");
  const [modal, setModal] = useState<"import" | "text" | null>(null); const [newEditor, setNewEditor] = useState<Editor>(makeEditor());
  const [versionImport, setVersionImport] = useState(false);
  const [error, setError] = useScopedError(); const [notice, setNotice] = useFeedbackNotice(active); const [conflict, setConflict] = useState(false); const [busy, setBusy] = useState(false);
  const [reviews, setReviews] = useState<ReviewSummary[]>([]); const [review, setReview] = useState<ContentReview | null>(null); const [reviewLoading, setReviewLoading] = useState(false);
  const [period, setPeriod] = useState<"weekly" | "monthly">("weekly"); const [dates, setDates] = useState(reviewDates("weekly"));
  const [actionEdits, setActionEdits] = useState<Record<string, { title: string; brief: string }>>({});
  const [publicationForm, setPublicationForm] = useState({ platform: "douyin", account_name: "", work_url: "", published_at: localInputTime(), title: "", body: "", tags: "", media_job_id: "" });
  const [publicationId, setPublicationId] = useState("");
  const [metricForm, setMetricForm] = useState({ observed_at: localInputTime(), source: "manual" as "manual" | "export", source_note: "", values: Object.fromEntries(metricKeys.map(key => [key, ""])) as Record<MetricKey, string> });
  const [commentForm, setCommentForm] = useState({ author: "", text: "", observed_at: localInputTime(), source_note: "" });
  const busyRef = useRef(false); const listSeq = useRef(0); const detailSeq = useRef(0); const reviewSeq = useRef(0);
  const scope = useRef({ userId, active, mounted: true }); scope.current.userId = userId; scope.current.active = active;
  const selectedRef = useRef(selectedId); selectedRef.current = selectedId;
  const requestIds = useRef(new Map<string, string>());
  const authRef = useRef(onAuthError); authRef.current = onAuthError;
  useEffect(() => { scope.current.mounted = true; return () => { scope.current.mounted = false; listSeq.current++; detailSeq.current++; reviewSeq.current++; }; }, []);
  const requestId = (key: string, input: unknown) => {
    const signature = `${key}:${JSON.stringify(input)}`;
    let id = requestIds.current.get(signature);
    if (!id) { id = crypto.randomUUID(); requestIds.current.set(signature, id); }
    return id;
  };
  const fail = useCallback((reason: unknown) => {
    if (reason instanceof ApiError && isAuthenticationError(reason)) authRef.current(reason);
    else { setError(reason instanceof Error ? reason : "操作未完成，请重试。"); if (reason instanceof ApiError && reason.status === 409) setConflict(true); }
  }, []);
  const handledWorkflowReference = useRef('');
  useEffect(() => { if (!active || !workflowReference || handledWorkflowReference.current === workflowReference.token) return;
    handledWorkflowReference.current=workflowReference.token;setQ(workflowReference.number);setQuery(workflowReference.number);setStage('');setSource('');setOffset(0);setTab('library');
    const dirty=detail&&JSON.stringify(editor)!==JSON.stringify(makeEditor(detail.item));
    if(dirty)setNotice('已按所选任务筛选。当前未保存的内容仍保留，关闭详情后可查看目标任务。');
    else{selectedRef.current=null;detailSeq.current++;setSelectedId(null);setDetail(null);}
  }, [active, workflowReference?.token]);
  const loadList = useCallback(async (signal?: AbortSignal) => {
    if (!active || !scope.current.active || userId !== scope.current.userId) return;
    const seq = ++listSeq.current; const owner = userId;
    setListLoading(true); setListError("");
    try { const result = await service.list({ q: query, stage, source, limit: 50, offset }, signal);
      if (seq === listSeq.current && scope.current.mounted && owner === scope.current.userId) setList(result);
    } catch (reason) { if (seq === listSeq.current && !signal?.aborted && scope.current.mounted && owner === scope.current.userId) {
      if (reason instanceof ApiError && isAuthenticationError(reason)) authRef.current(reason); else setListError(reason instanceof Error ? reason : "内容暂时无法读取。");
    } } finally { if (seq === listSeq.current && scope.current.mounted && owner === scope.current.userId) setListLoading(false); }
  }, [active, userId, query, stage, source, offset]);
  const loadDetail = useCallback(async (id: string, signal?: AbortSignal, preserveEditor = false) => {
    if (!scope.current.active) return;
    const seq = ++detailSeq.current; const owner = scope.current.userId; setDetailLoading(true);
    try { const result = await service.detail(id, signal);
      if (seq !== detailSeq.current || !scope.current.mounted || owner !== scope.current.userId || id !== selectedRef.current) return;
      setDetail(result); if (!preserveEditor) setEditor(makeEditor(result.item)); setMediaSelection(result.item.current_media_job_id || "");
      setPublicationId(previous => result.publications.some(item => item.id === previous) ? previous : result.publications[0]?.id || "");
      setPublicationForm(previous => ({ ...previous, title: result.item.title, body: result.item.body, tags: result.item.tags.join("，"), media_job_id: result.item.current_media_job_id || "" }));
    } catch (reason) { if (seq === detailSeq.current && !signal?.aborted && scope.current.mounted && owner === scope.current.userId && id === selectedRef.current) fail(reason); }
    finally { if (seq === detailSeq.current && scope.current.mounted && owner === scope.current.userId) setDetailLoading(false); }
  }, [fail]);
  const loadReviews = useCallback(async (signal?: AbortSignal) => {
    if (!scope.current.active) return;
    const owner = scope.current.userId; const seq = ++reviewSeq.current; setReviewLoading(true);
    try { const result = await service.reviews(signal); if (seq === reviewSeq.current && scope.current.mounted && owner === scope.current.userId) setReviews(result.items); }
    catch (reason) { if (seq === reviewSeq.current && !signal?.aborted && scope.current.mounted && owner === scope.current.userId) fail(reason); }
    finally { if (seq === reviewSeq.current && scope.current.mounted && owner === scope.current.userId) setReviewLoading(false); }
  }, [fail]);
  useEffect(() => { const controller = new AbortController(); void loadList(controller.signal); return () => { controller.abort(); listSeq.current++; }; }, [loadList]);
  useEffect(() => {
    if (!active || tab !== "library") return;
    const controller = new AbortController(); let stopped = false; let timer: ReturnType<typeof setTimeout>;
    async function refreshProgress() { if (!document.hidden) await loadList(controller.signal); if (!stopped) timer = setTimeout(() => void refreshProgress(), 5000); }
    const visible = () => { if (!document.hidden) { clearTimeout(timer); void refreshProgress(); } };
    timer = setTimeout(() => void refreshProgress(), 5000); document.addEventListener("visibilitychange", visible);
    return () => { stopped = true; clearTimeout(timer); controller.abort(); document.removeEventListener("visibilitychange", visible); };
  }, [active, tab, loadList]);
  useEffect(() => { if (!active || !selectedId) return; const controller = new AbortController(); void loadDetail(selectedId, controller.signal); return () => { controller.abort(); detailSeq.current++; }; }, [active, selectedId, userId, loadDetail]);
  useEffect(() => { if (!active || tab !== "reviews") return; const controller = new AbortController(); void loadReviews(controller.signal); return () => { controller.abort(); reviewSeq.current++; }; }, [active, tab, userId, loadReviews]);
  useEffect(() => {
    if (!active || tab !== "monitor" || !list || listLoading) return;
    const controller = new AbortController(); const owner = userId; const candidates = list.items.filter(item => item.publication_count > 0);
    setMonitorLoading(candidates.length > 0); setMonitorError("");
    async function readPublications() {
      const results: Record<string, ContentDetail> = {}; let next = 0; let failures = 0;
      await Promise.all(Array.from({ length: Math.min(4, candidates.length) }, async () => {
        while (next < candidates.length && !controller.signal.aborted) {
          const item = candidates[next++];
          try { results[item.id] = await service.detail(item.id, controller.signal); }
          catch (reason) { if (!controller.signal.aborted) { failures++; if (reason instanceof ApiError && isAuthenticationError(reason)) { controller.abort(); authRef.current(reason); } } }
        }
      }));
      if (controller.signal.aborted || !scope.current.mounted || owner !== scope.current.userId) return;
      setMonitorDetails(results); setMonitorLoading(false);
      if (failures) setMonitorError(`${failures} 条内容的发布记录暂时无法读取，请刷新后重试。`);
    }
    void readPublications(); return () => controller.abort();
  }, [active, tab, list, listLoading, userId]);
  const previousUser = useRef(userId);
  useEffect(() => { if (previousUser.current === userId) return; previousUser.current = userId;
    setList(null); setDetail(null); setSelectedId(null); setReview(null); setReviews([]); setModal(null); setError(""); setNotice(""); setActionEdits({}); setMonitorDetails({}); requestIds.current.clear();
  }, [userId]);
  async function mutate(action: () => Promise<void>, message: string) {
    if (busyRef.current || !scope.current.active) return;
    const owner = userId; busyRef.current = true; setBusy(true); setError(""); setNotice(""); setConflict(false);
    try { await action(); if (scope.current.mounted && owner === scope.current.userId) setNotice(message); }
    catch (reason) { if (scope.current.mounted && owner === scope.current.userId) fail(reason); }
    finally { busyRef.current = false; if (scope.current.mounted && owner === scope.current.userId) setBusy(false); }
  }
  function openItem(id: string, nextTab: DetailTab = "content") { if (busyRef.current) return; setError(""); setConflict(false); setDetailTab(nextTab); if (id !== selectedId) setDetail(null); selectedRef.current = id; setSelectedId(id); }
  function closeDetail() { if (busyRef.current) return; detailSeq.current++; selectedRef.current = null; setSelectedId(null); setDetail(null); setError(""); setConflict(false); }
  function openImport(asVersion = false) { setModal("import"); setNewEditor(asVersion && detail ? makeEditor(detail.item) : makeEditor()); setVersionImport(asVersion); setError(""); }
  function openText() { setNewEditor(makeEditor()); setModal("text"); setVersionImport(false); setError(""); }
  function closeModal() { if (!busyRef.current) { setModal(null); setError(""); } }
  async function createItem() {
    const input = { title: newEditor.title.trim(), topic: newEditor.topic.trim(), direction: newEditor.direction.trim(), body: newEditor.body, tags: tagsFrom(newEditor.tags), format: newEditor.format };
    if (!input.title) { setError("请填写标题。"); return; }
    await mutate(async () => {
      const result = await service.create({ ...input, request_id: requestId("create:text", input) });
      if (!scope.current.mounted || userId !== scope.current.userId) return;
      setModal(null); selectedRef.current = result.item.id; setSelectedId(result.item.id); setDetail(null); setDetailTab("content");
      await loadList(); await loadDetail(result.item.id);
    }, "文字内容已保存。");
  }
  async function saveItem() {
    if (!detail) return; const item = detail.item;
    const input = { title: editor.title.trim(), topic: editor.topic.trim(), direction: editor.direction.trim(), body: editor.body, tags: tagsFrom(editor.tags), stage: editor.stage };
    await mutate(async () => { await service.update(item.id, item.version, input); await loadDetail(item.id); await loadList(); }, "内容资料已保存。");
  }
  async function selectMedia() {
    if (!detail || !mediaSelection) return; const item = detail.item;
    await mutate(async () => { await service.selectMedia(item.id, item.version, mediaSelection); await loadDetail(item.id, undefined, true); await loadList(); }, "当前视频版本已更新。");
  }
  async function saveCover(file?: File, kind: "default" | "portrait" | "landscape" = "default") {
    if (!detail || !file) return; const item = detail.item;
    await mutate(async () => { await service.cover(item.id, item.version, file, kind); await loadDetail(item.id, undefined, true); await loadList(); }, "封面已保存，已有发布版本保留。");
  }
  async function addPublication() {
    if (!detail) return; const id = detail.item.id;
    const { media_job_id, ...fields } = publicationForm;
    const input = { ...fields, tags: tagsFrom(publicationForm.tags), published_at: new Date(publicationForm.published_at).toISOString(), ...(media_job_id ? { media_job_id } : {}) };
    if (!input.account_name.trim() || !safeLink(input.work_url)) { setError("请填写账号名称和有效的作品链接。"); return; }
    await mutate(async () => { const result = await service.addPublication(id, { ...input, request_id: requestId(`publication:${id}`, input) }); setPublicationId(result.publication.id); await loadDetail(id); await loadList(); setPublicationForm(previous => ({ ...previous, account_name: "", work_url: "" })); }, "已发布作品已关联，下一步可录入表现数据。");
  }
  async function addMetrics() {
    if (!detail || !publicationId) return; const id = detail.item.id; const values = emptyMetrics();
    for (const key of metricKeys) { const raw = metricForm.values[key].trim(); if (raw === "") continue; const value = Number(raw); if (!Number.isSafeInteger(value) || value < 0) { setError(`${metricNames[key]}请填写非负整数，未知数据请留空。`); return; } values[key] = value; }
    if (metricKeys.every(key => values[key] === null)) { setError("请至少录入一项数据，未知指标留空。"); return; }
    const input = { observed_at: new Date(metricForm.observed_at).toISOString(), source: metricForm.source, source_note: metricForm.source_note.trim(), metrics: values };
    await mutate(async () => { await service.addMetrics(publicationId, { ...input, request_id: requestId(`metric:${publicationId}`, input) }); await loadDetail(id); await loadList(); }, "数据已保存，可在采集历史中查看统计时间和来源。");
  }
  async function addComment() {
    if (!detail || !publicationId) return; const id = detail.item.id;
    const input = { ...commentForm, text: commentForm.text.trim(), observed_at: new Date(commentForm.observed_at).toISOString() };
    await mutate(async () => { await service.addComment(publicationId, { ...input, request_id: requestId(`comment:${publicationId}`, input) }); await loadDetail(id); setCommentForm(previous => ({ ...previous, text: "", author: "" })); }, "评论已保存，可作为后续选题依据。");
  }
  async function createReview() {
    if (dates.start > dates.end) { setError("起始日期不能晚于结束日期。"); return; }
    const input = { period, ...dates };
    await mutate(async () => { const result = await service.createReview({ ...input, request_id: requestId("review", input) }); requestIds.current.delete("review:"+JSON.stringify(input)); setReview(result.review); await loadReviews(); }, "本次复盘已保存，可回看数据依据并创建下一轮选题。");
  }
  async function selectReview(id: string) {
    if (busyRef.current) return; const owner = userId; const seq = ++reviewSeq.current; setReviewLoading(true); setError("");
    try { const result = await service.review(id); if (seq === reviewSeq.current && scope.current.mounted && owner === scope.current.userId) setReview(result.review); }
    catch (reason) { if (seq === reviewSeq.current && scope.current.mounted && owner === scope.current.userId) fail(reason); }
    finally { if (seq === reviewSeq.current && scope.current.mounted && owner === scope.current.userId) setReviewLoading(false); }
  }
  async function addAction(suggestionId: string) {
    if (!review) return; const suggestion = review.suggestions.find(item => item.id === suggestionId); if (!suggestion) return;
    const edit = actionEdits[suggestionId] || { title: suggestion.title, brief: suggestion.reason }; const reviewId = review.id;
    if (!edit.title.trim() || !edit.brief.trim()) { setError("请补充选题标题和创作要求。"); return; }
    const input = { suggestion_id: suggestionId, title: edit.title.trim(), brief: edit.brief.trim() };
    await mutate(async () => { const result = await service.addAction(reviewId, { ...input, request_id: requestId(`action:${reviewId}`, input) }); setReview(previous => previous?.id === reviewId ? { ...previous, actions: [...previous.actions.filter(action => action.id !== result.action.id), result.action] } : previous); }, "选题已加入，状态为待写稿。可打开后继续创作。");
  }
  function previewCover(item: CoverContent, url = item.cover_url) {
    if (!url) return;
    const describe = (content: CoverContent, imageUrl: string): CoverPreviewImage => ({
      url: imageUrl, title: content.title, description: content.body,
      metadata: `${sourceNames[content.source]} · ${stageNames[content.stage]} · ${content.publication_count} 条平台发布记录`,
    });
    const candidates = selectedId
      ? [item.cover_url, item.covers?.portrait, item.covers?.landscape].filter((imageUrl): imageUrl is string => Boolean(imageUrl)).map(imageUrl => describe(item, imageUrl))
      : (list?.items || []).filter(content => content.cover_url).map(content => describe(content, content.cover_url!));
    if (!candidates.some(image => image.url === url)) candidates.unshift(describe(item, url));
    const images = Array.from(new Map(candidates.map(image => [image.url, image])).set(url, describe(item, url)).values());
    setCoverPreview({ owner: userId, images, initialUrl: url });
  }
  const selectedPublication = detail?.publications.find(item => item.id === publicationId);
  const selectedVersion = detail?.versions.find(item => item.media_job_id === mediaSelection);
  const feedback = <>{error && <div className="cc-error" role="alert"><p>{error}</p>{conflict && selectedId && <button type="button" className="secondary" disabled={busy || detailLoading} onClick={() => { setError(""); setConflict(false); void loadDetail(selectedId); }}>重新读取最新版本</button>}</div>}{notice && <p className="cc-notice" role="status">{notice}</p>}</>;
  const publicationPicker = <label>选择平台作品<select required value={publicationId} onChange={e => setPublicationId(e.target.value)}><option value="" disabled>请选择已关联的发布记录</option>{detail?.publications.map(item => <option key={item.id} value={item.id}>{platformNames[item.platform] || item.platform} · {item.account_name} · {item.title}</option>)}</select></label>;
  return <section className="content-center" aria-label="内容中心">
    {(tab==="analytics"||tab==="reviews") && <h1 className="cc-visually-hidden">{tab==="reviews"?"复盘与选题":"账号分析"}</h1>}
    {tab !== "analytics" && tab !== "reviews" && <header className="cc-heading"><div><p className="cc-eyebrow">原创内容 · 全流程管理</p><h1>内容中心</h1><p>把每条内容、平台版本和反馈连起来，持续改进下一轮创作。</p></div><div className="cc-heading-actions"><button type="button" className="secondary" disabled={busy} onClick={onOpenLegacyWorkspace}>台账来源</button><button type="button" className="secondary" disabled={busy} onClick={openText}>新建文字内容</button><button type="button" className="primary" disabled={busy} onClick={() => openImport()}>导入原创视频</button></div></header>}
    <nav className="cc-tabs" aria-label="内容中心功能">{([["library", "内容库"], ["analytics", "账号分析"], ["reviews", "复盘与选题"]] as const).map(([key, name]) => <button type="button" key={key} aria-pressed={tab === key || (tab === "monitor" && key === "analytics")} onClick={() => { setTab(key); setError(""); }}>{name}</button>)}</nav>
    {active && tab === "analytics" && <AccountAnalytics key={userId} id={analyticsAccountId} select={setAnalyticsAccountId} onReview={target=>{setEpisodeTarget(target);setReviewMode("episode");setTab("reviews");}} onAuthError={onAuthError} onManual={()=>setTab("monitor")} onOpenContent={openItem} onManagePlatformAccounts={onManagePlatformAccounts}/>}
    {!modal && !selectedId && feedback}
    {(tab === "library" || tab === "monitor") && <>
      <div className="cc-stat-row">{([["全部内容", list?.summary.total], ["待发布", list?.summary.ready], ["已发布内容", list?.summary.published], ["数据待补", list?.summary.needs_data]] as const).map(([name, value]) => <div key={name}><span>{name}</span><strong>{countText(value)}</strong></div>)}</div>
      <form className="cc-toolbar" onSubmit={event => { event.preventDefault(); setQuery(q.trim()); setOffset(0); }}><label className="cc-search"><span className="cc-visually-hidden">搜索原创内容</span><input value={q} onChange={e => setQ(e.target.value)} placeholder="搜索标题、主题或文案" /><button type="submit" className="secondary" disabled={listLoading}>搜索</button></label><label><span className="cc-visually-hidden">内容阶段</span><select aria-label="内容阶段" value={stage} onChange={e => { setStage(e.target.value); setOffset(0); }}><option value="">全部阶段</option>{Object.entries(stageNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label><label><span className="cc-visually-hidden">内容来源</span><select aria-label="内容来源" value={source} onChange={e => { setSource(e.target.value); setOffset(0); }}><option value="">全部来源</option>{Object.entries(sourceNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label><div className="cc-view-buttons">{tab === "library" && <><button type="button" className="secondary" aria-pressed={view === "cards"} onClick={() => setView("cards")}>卡片</button><button type="button" className="secondary" aria-pressed={view === "list"} onClick={() => setView("list")}>列表</button></>}<button type="button" className="text-button" disabled={listLoading || busy} onClick={() => void loadList()}>刷新</button></div></form>
      {listLoading && <p className="cc-loading" role="status">正在读取原创内容…</p>}
      {listError && <div className="cc-error" role="alert"><p>{listError}</p><button type="button" className="secondary" disabled={listLoading} onClick={() => void loadList()}>重新读取内容</button></div>}
      {tab === "monitor" ? <><div className="cc-section-title"><h2>逐条内容的数据记录</h2><Help>查看各平台作品和历史数据记录。当前支持手工录入；从平台导出的数据可逐项补录。</Help></div>
        {monitorLoading && <p className="cc-loading" role="status">正在读取平台作品和最近数据…</p>}{monitorError && <p className="cc-error" role="alert">{monitorError}</p>}
        <div className="cc-monitor-list">{list?.items.filter(item => item.publication_count > 0).map(item => <section key={item.id} className="cc-monitor-content"><header className="cc-monitor-row"><button type="button" className="cc-cover-open" aria-label={`查看封面：${item.title}`} disabled={!item.cover_url} onClick={() => previewCover(item)}><Cover item={item} /></button><div><h3>{item.title}</h3><p>{item.topic || "主题未填写"} · {sourceNames[item.source]}</p><span>{item.publication_count} 条平台发布记录 · {item.metric_count} 次数据采集</span></div><div className="cc-monitor-state"><span className={`cc-badge ${item.metric_count ? "cc-badge-data" : "cc-badge-pending"}`}>{item.metric_count ? "已有数据记录" : "数据待补"}</span><button type="button" className="secondary" onClick={() => openItem(item.id, "metrics")}>查看数据与录入</button></div></header>
          {monitorDetails[item.id]?.publications.map(publication => { const snapshot = monitorDetails[item.id].snapshots.find(value => value.publication_id === publication.id && value.observed_at === publication.latest_observed_at); return <div key={publication.id} className="cc-monitor-publication"><PublicationCard outcomes={leadFeedback.data?.outcomes} stats={leadFeedback.data?.works} onAcquire={onAcquire} publication={publication} onMetrics={() => { setPublicationId(publication.id); openItem(item.id, "metrics"); }} />{snapshot && <p className="cc-help">最近数据来源：{snapshot.source === "export" ? "平台导出数据补录" : snapshot.source === "manual" ? "平台后台手工记录" : snapshot.source} · {snapshot.source_note || "未补充备注"} · 保存于 {timeText(snapshot.collected_at)}</p>}</div>; })}
        </section>)}</div>{!listLoading && !listError && !list?.items.some(item => item.publication_count > 0) && <div className="cc-empty"><h2>关联已发布作品，开始记录表现</h2><p>在内容详情中补录平台、账号和作品链接，再保存播放、点赞、评论等数据。</p><button className="secondary" type="button" onClick={() => setTab("library")}>前往内容库</button></div>}</> : <>
        <div className={`cc-content-grid cc-${view}`} aria-label="原创内容列表">{list?.items.map(item => <article className="cc-content-card" key={item.id}>{item.workflow_business_number && <TaskNumber label="任务编号" value={item.workflow_business_number} />}<div className="cc-card-preview"><button type="button" className="cc-cover-open" aria-label={item.cover_url ? `查看封面：${item.title}` : `查看内容：${item.title}`} onClick={() => item.cover_url ? previewCover(item) : openItem(item.id)}><Cover item={item} /></button><div className="cc-cover-tools">{item.cover_url && <button type="button" className="text-button" aria-label={`放大封面：${item.title}`} onClick={() => previewCover(item)}>查看大图</button>}</div></div><button type="button" className="cc-card-open" aria-label={`查看内容：${item.title}`} onClick={() => openItem(item.id)}><div className="cc-card-body"><div className="cc-card-meta"><span>{sourceNames[item.source]}</span><span className={`cc-badge cc-badge-${item.stage}`}>{stageNames[item.stage]}</span></div><h2>{item.title}</h2>{item.execution && <span className="we-list-status">{item.execution.stages.find(stage => stage.id === item.execution?.current_stage)?.label} · {workflowStatus(item.execution.status)}</span>}<p>{item.topic || "主题未填写"}{item.direction ? ` · ${item.direction}` : ""}</p><div className="cc-tags">{item.tags.slice(0, 3).map(tag => <span key={tag}>#{tag}</span>)}</div><footer><span>{item.publication_count} 条平台发布记录</span><time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleDateString("zh-CN")}</time></footer></div></button></article>)}</div>
        {!listLoading && !listError && list?.items.length === 0 && <div className="cc-empty"><span className="cc-empty-icon" aria-hidden="true">▤</span><h2>{query || stage || source ? "没有符合条件的内容" : "你的原创内容，从这里统一管理"}</h2><p>{query || stage || source ? "换一个关键词或筛选条件继续查找。" : "工作台制作的视频与本机录制的作品，都可以保存标题、封面、文案和发布记录。"}</p><button className="primary" type="button" onClick={() => openImport()}>导入原创视频</button></div>}
      </>}
      {list && list.total > 50 && <div className="cc-pagination"><span>共 {list.total} 条 · 第 {Math.floor(offset / 50) + 1} 页</span><button type="button" className="secondary" disabled={offset === 0 || listLoading} onClick={() => setOffset(value => Math.max(0, value - 50))}>上一页</button><button type="button" className="secondary" disabled={offset + 50 >= list.total || listLoading} onClick={() => setOffset(value => value + 50)}>下一页</button></div>}
    </>}
    {tab==="reviews"&&reviewMode==="period"&&<div className="er-mode"><button aria-pressed={false} onClick={()=>setReviewMode("episode")}>作品复盘</button><button aria-pressed={reviewMode==="period"} onClick={()=>setReviewMode("period")}>周／月复盘</button></div>}
    {active&&tab==="reviews"&&reviewMode==="episode"&&<EpisodeReviews onPeriod={()=>setReviewMode("period")} initial={episodeTarget} onOpenCreation={onOpenCreation} onAuthError={onAuthError}/>}
    {tab === "reviews" && reviewMode==="period" && <div className="cc-review-workspace"><section className="cc-review-controls"><div className="cc-section-title"><h2>把复盘变成下一轮选题</h2><Help>按周或月查看已记录的数据；建议加入选题后，可在创作中继续写稿。</Help></div><form onSubmit={event => submit(event, createReview)} className="cc-review-form"><label>复盘周期<select value={period} onChange={e => { const value = e.target.value as "weekly" | "monthly"; setPeriod(value); setDates(reviewDates(value)); }}><option value="weekly">每周复盘</option><option value="monthly">每月复盘</option></select></label><label>起始日期<input required type="date" value={dates.start} onChange={e => setDates(previous => ({ ...previous, start: e.target.value }))} /></label><label>结束日期<input required type="date" value={dates.end} min={dates.start} onChange={e => setDates(previous => ({ ...previous, end: e.target.value }))} /></label><button type="submit" className="primary" disabled={busy}>{busy ? "正在生成…" : "生成复盘"}</button></form><div className="cc-review-history"><label>历史复盘<select aria-label="历史复盘" value={review?.id || ""} disabled={reviewLoading || busy} onChange={e => void selectReview(e.target.value)}><option value="" disabled>选择一份已保存的复盘</option>{reviews.map(item => <option key={item.id} value={item.id}>{item.period === "weekly" ? "周" : "月"}复盘 · {item.start} 至 {item.end}</option>)}</select></label><button type="button" className="text-button" disabled={reviewLoading || busy} onClick={() => void loadReviews()}>刷新历史</button></div></section>
      {reviewLoading && <p className="cc-loading" role="status">正在读取复盘记录…</p>}
      {!review && !reviewLoading && <div className="cc-empty"><h2>先记录表现，再决定怎么改进</h2><p>记录作品的播放、互动等数据后，可比较各平台账号的表现，查看改进建议。未填写的数据会单独标明。</p></div>}
      {review && <section className="cc-review-result" aria-label="复盘报告"><header><div><h2>{review.period === "weekly" ? "周" : "月"}复盘 · {review.start} 至 {review.end}</h2><p className="cc-help">保存于 {timeText(review.created_at)}</p></div><span className="cc-badge">已保存</span></header><div className="cc-stat-row"><div><span>本地内容数量</span><strong>{review.coverage.content_count}</strong></div><div><span>{review.source_counts?"纳入统计的作品":"平台发布记录"}</span><strong>{review.coverage.publication_count}</strong></div><div><span>有数据的作品</span><strong>{review.coverage.publications_with_data}</strong></div><div><span>{review.source_counts?"暂无精确数据":"数据待补"}</span><strong>{review.coverage.missing_data_count}</strong></div></div>
        {review.source_counts&&<p className="cc-help">账号采集 {review.source_counts.auto_works} 条，其中 {review.source_counts.matched_works} 条已合并发布台账、{review.source_counts.account_only} 条仅在账号采集里。另有 {review.source_counts.unconfirmed_records} 条台账记录尚未证实发布，未计入作品。{Boolean(review.source_counts.unidentified_works)&&"有 "+review.source_counts.unidentified_works+" 条已纳入的台账记录缺少账号标识或作品 ID，暂按独立记录展示。"}</p>}
        <h3>按平台和账号比较</h3><Help>{review.source_counts?"累计值按期末前各作品最近的精确记录汇总。区间新增要求期初（UTC 起始日零点或前一天）和期内均有可比较的值。覆盖不全时列出原因。":"历史报告按保存时的口径展示。缺少起始数据时，区间新增显示为横杠。"}</Help><div className="cc-table-scroll"><table className="cc-report-table"><thead><tr><th>平台 / 账号</th><th>数据覆盖</th>{metricKeys.map(key => <th key={key}>{metricNames[key]}<small>累计 / 区间新增</small></th>)}</tr></thead><tbody>{review.platforms.map((item, index) => <tr key={`${item.platform}:${item.account_name}:${index}`}><td><strong>{platformNames[item.platform] || item.platform}</strong><small>{item.account_name}</small>{item.account_work_count===0&&<small>截至期末无账号采集记录</small>}{item.first_observed_at&&<small>最早记录 {item.first_observed_at.slice(0,10)} UTC</small>}</td><td>{item.with_data_count} / {item.publication_count}</td>{review.source_counts&&item.with_data_count===0?<td colSpan={metricKeys.length}><strong>本期没有可汇总的精确数据</strong><small>{item.account_work_count?"账号采集记录中尚无精确播放或互动数。":"这些作品只有发布台账记录。"}{["douyin","xhs","wxSph","bilibili","kuaishou"].includes(item.platform)?"可在账号分析核对同步状态。":"可在发布台账补录已核对的指标。"}</small></td>:metricKeys.map(key => <td key={key}>{countText(item.metrics?.[key])}<small>{item.delta_metrics?.[key]==null&&item.delta_reasons?.[key]?Object.entries(item.delta_reasons[key]||{}).map(([reason,n])=>reason+" "+n+" 条").join("，"):countText(item.delta_metrics?.[key])}</small>{item.metric_coverage && <small>覆盖 {item.metric_coverage[key]} / {item.publication_count} 条</small>}</td>)}</tr>)}</tbody></table>{review.platforms.length === 0 && <p className="cc-help">该周期没有可比较的平台发布记录。</p>}</div>
        {review.top_contents.length > 0 && <><h3>作品表现与数据</h3><div className="cc-evidence-list">{review.top_contents.map(item => <article key={item.publication_id}><div>{item.content_id?<button type="button" className="text-button" onClick={() => openItem(item.content_id!, "metrics")}>{item.title}</button>:item.account_id&&item.work_id&&(["douyin","xhs","wxSph","bilibili","kuaishou"].includes(item.platform))?<button type="button" className="text-button" onClick={()=>{setEpisodeTarget({platform:item.platform as EpisodeTarget["platform"],accountId:item.account_id!,workId:item.work_id!});setReviewMode("episode");}}>{item.title}</button>:item.title}<p>{platformNames[item.platform] || item.platform} · {item.account_name} · 数据截至 {timeText(item.observed_at)}</p><small>{item.work_id?"平台作品 "+item.work_id:"发布记录 "+item.publication_id}</small></div><Metrics metrics={item.metrics} /></article>)}</div></>}
        {review.limitations.length > 0 && <div className="cc-limitations"><h3>本次复盘的依据与限制</h3><ul>{review.limitations.map((text, index) => <li key={index}>{text}</li>)}</ul></div>}
        <h3>下一轮内容建议</h3><Help>可先修改标题和创作要求，再加入选题。加入后创建“待写稿”任务，不会自动生成或发布。</Help><div className="cc-suggestions">{review.suggestions.map(suggestion => { const edit = actionEdits[suggestion.id] || { title: suggestion.title, brief: suggestion.reason }; const existing = review.actions.find(action => action.suggestion_id === suggestion.id); return <article key={suggestion.id}><span className="cc-badge">{dimensionNames[suggestion.dimension] || suggestion.dimension}</span><label>选题标题<input maxLength={180} disabled={Boolean(existing)} value={existing?.title || edit.title} onChange={e => setActionEdits(previous => ({ ...previous, [suggestion.id]: { ...edit, title: e.target.value } }))} /></label><label>创作要求<textarea rows={3} disabled={Boolean(existing)} value={edit.brief} onChange={e => setActionEdits(previous => ({ ...previous, [suggestion.id]: { ...edit, brief: e.target.value } }))} /></label><details><summary>查看建议依据</summary><p>{suggestion.reason}</p>{suggestion.evidence_ids.length ? <p className="cc-help">相关数据：{suggestion.evidence_ids.join("、")}</p> : <p className="cc-help">还没有作品数据，请先填写播放、互动等数据。</p>}</details>{existing ? <><p className="cc-help">已加入选题，可在创作中继续修改。</p><button type="button" className="secondary" onClick={() => onOpenCreation(existing.creation_id)}>打开创作</button></> : <button type="button" className="primary" disabled={busy} onClick={() => void addAction(suggestion.id)}>加入选题</button>}</article>; })}</div>{review.suggestions.length === 0 && <p className="cc-help">本次没有足够依据形成内容建议。</p>}
        {review.actions.length > 0 && <><h3>已加入的选题</h3><div className="cc-action-list">{review.actions.map(action => <article key={action.id}><div><strong>{action.title}</strong><p>待写稿 · 已保存为创作任务</p></div><button type="button" className="secondary" onClick={() => onOpenCreation(action.creation_id)}>打开创作</button></article>)}</div></>}
      </section>}
    </div>}
    {selectedId && !modal && active && <MediaDialog title={detail?.item.title || "内容详情"} onClose={closeDetail}><div className="cc-detail">{feedback}{detailLoading && <p role="status" className="cc-loading">正在读取内容详情…</p>}{!detailLoading && !detail && <button type="button" className="secondary" onClick={() => void loadDetail(selectedId)}>重新读取内容详情</button>}{detail && <>
      <div className="cc-detail-heading"><div>{detail.item.workflow_business_number && <TaskNumber label="任务编号" value={detail.item.workflow_business_number} />}<span className="cc-badge">{sourceNames[detail.item.source]}</span><span className={`cc-badge cc-badge-${detail.item.stage}`}>{stageNames[detail.item.stage]}</span><p className="cc-help">更新于 {timeText(detail.item.updated_at)} · 资料版本 {detail.item.version}</p></div><div className="cc-heading-actions">{detail.item.creation_id && <button type="button" className="secondary" disabled={busy} onClick={() => onOpenCreation(detail.item.creation_id!)}>打开原稿</button>}{!onPrepareContent && detail.item.covers && <label className="cc-publish-cover-label">发布封面<select aria-label="发布封面" value={publishCoverKind} onChange={e => setPublishCoverKind(e.target.value as "portrait" | "landscape")}><option value="portrait">竖版优先</option><option value="landscape">横版优先</option></select></label>}{onPrepareContent && <button type="button" className="primary" disabled={busy || !detail.item.current_media_job_id} onClick={() => onPrepareContent(detail.item.id)}>标题封面</button>}<button type="button" className={onPrepareContent ? "secondary" : "primary"} disabled={busy || !detail.item.current_media_job_id} onClick={() => onOpenPublish(detail.item.current_media_job_id!, detail.item.title, detail.item.body, detail.item.covers?.[publishCoverKind] || detail.item.cover_url, detail.item.tags)}>前往发布</button></div></div>
      {!!detail.item.source_issues?.length && <div className="cc-limitations" role="status"><h3>部分来源资料尚未收录</h3><ul>{detail.item.source_issues.map((issue, index) => <li key={`${issue.source}:${issue.source_id}:${index}`}>{issue.message}</li>)}</ul></div>}
      {!detail.item.current_media_job_id && <Help>文字内容可先关联已发布作品；视频内容导入成片后可进入发布。</Help>}
      <nav className="cc-detail-tabs" aria-label="内容详情功能">{([["content", "内容与版本"], ...(detail.item.execution ? [["progress", "制作进度"] as const] : []), ["publications", "平台发布记录"], ["metrics", "数据记录"], ["comments", "评论反馈"]] as const).map(([key, name]) => <button type="button" key={key} aria-pressed={detailTab === key} disabled={busy} onClick={() => setDetailTab(key)}>{name}</button>)}</nav>
      {detailTab === "progress" && <>{progress.error && <p className="cc-error" role="status">{progress.error}<button type="button" className="text-button" onClick={progress.refresh}>重试</button></p>}{(progress.execution || detail.item.execution) && <WorkflowExecutionProgress execution={(progress.execution || detail.item.execution)!} onNavigate={onNavigateTask ? target => { closeDetail(); onNavigateTask(target); } : undefined} onAuthError={onAuthError} onUpdated={progress.setExecution} />}</>}
      {detailTab === "content" && <div className="cc-detail-content"><section className="cc-preview"><button type="button" className="cc-cover-open" aria-label={`查看封面：${detail.item.title}`} disabled={!detail.item.cover_url} onClick={() => previewCover(detail.item)}><Cover item={detail.item} /></button>{detail.item.media_url && <MediaPreview aria-label="预览当前内容视频" controls preload="metadata" src={detail.item.media_url} />}{(["portrait", "landscape"] as const).map(kind => <div key={kind}>{detail.item.covers?.[kind] && <button type="button" className="cc-publication-cover-open" aria-label={kind === "portrait" ? "查看竖版封面大图" : "查看横版封面大图"} onClick={() => previewCover(detail.item, detail.item.covers?.[kind])}><img className="cc-publication-cover" src={detail.item.covers[kind]} alt={kind === "portrait" ? "竖版封面" : "横版封面"} /></button>}<label className="cc-file-action">{kind === "portrait" ? "更换竖版封面" : "更换横版封面"}<input type="file" accept="image/png,image/jpeg" disabled={busy} onChange={e => { void saveCover(e.target.files?.[0], kind); e.currentTarget.value = ""; }} /></label></div>)}<h3>视频版本</h3><label>历史视频版本<select aria-label="历史视频版本" value={mediaSelection} onChange={e => setMediaSelection(e.target.value)} disabled={busy}><option value="">没有视频版本</option>{mediaVersions(detail.versions).map(version => <option key={version.id} value={version.media_job_id!}>版本 {version.number} · {timeText(version.created_at)}</option>)}</select></label>{selectedVersion && <p className="cc-help">{selectedVersion.title} · {selectedVersion.media_job_id === detail.item.current_media_job_id ? "当前使用" : "历史版本"}</p>}<div className="cc-actions"><button type="button" className="secondary" disabled={busy || !mediaSelection || mediaSelection === detail.item.current_media_job_id} onClick={() => void selectMedia()}>设为当前视频</button><button type="button" className="secondary" disabled={busy} onClick={() => openImport(true)}>导入新视频版本</button></div><Help>每次更新保留历史版本，已关联的平台作品仍引用发布时的版本。</Help></section><form className="cc-form" onSubmit={event => submit(event, saveItem)}><fieldset disabled={busy || detailLoading}><EditFields value={editor} onChange={setEditor} includeFormat={detail.item.format !== "video"} /><label>内容阶段<select value={editor.stage} onChange={e => setEditor(previous => ({ ...previous, stage: e.target.value as ContentStage }))}>{Object.entries(stageNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label><button type="submit" className="primary">{busy ? "正在保存…" : "保存内容资料"}</button></fieldset></form></div>}
      {detailTab === "publications" && <><div className="cc-publications">{detail.publications.map(item => <PublicationCard outcomes={leadFeedback.data?.outcomes} stats={leadFeedback.data?.works} onAcquire={onAcquire} key={item.id} publication={item} onMetrics={() => { setPublicationId(item.id); setDetailTab("metrics"); }} />)}</div>{!detail.publications.length && <Help>尚未关联平台作品。已在平台发布的内容，也可以在下面补录。</Help>}<form className="cc-form cc-subform" onSubmit={event => submit(event, addPublication)}><h3>关联已发布作品</h3><Help>填写实际发布信息；此操作只保存关联记录，不会向平台发送内容。</Help><fieldset disabled={busy}><div className="cc-form-row"><label>发布平台<select value={publicationForm.platform} onChange={e => setPublicationForm(previous => ({ ...previous, platform: e.target.value }))}>{Object.entries(platformNames).map(([key, name]) => <option key={key} value={key}>{name}</option>)}</select></label><label>账号名称<input required maxLength={120} value={publicationForm.account_name} onChange={e => setPublicationForm(previous => ({ ...previous, account_name: e.target.value }))} /></label></div><label>作品链接<input required type="url" value={publicationForm.work_url} onChange={e => setPublicationForm(previous => ({ ...previous, work_url: e.target.value }))} placeholder="粘贴该平台作品的完整链接" /></label><div className="cc-form-row"><label>发布时间<input required type="datetime-local" value={publicationForm.published_at} onChange={e => setPublicationForm(previous => ({ ...previous, published_at: e.target.value }))} /></label><label>实际视频版本<select value={publicationForm.media_job_id} onChange={e => setPublicationForm(previous => ({ ...previous, media_job_id: e.target.value }))}><option value="">当前内容版本</option>{mediaVersions(detail.versions).map(version => <option key={version.id} value={version.media_job_id!}>版本 {version.number} · {version.title}</option>)}</select></label></div><label>最终发布标题<input required maxLength={180} value={publicationForm.title} onChange={e => setPublicationForm(previous => ({ ...previous, title: e.target.value }))} /></label><label>最终发布文案<textarea rows={3} value={publicationForm.body} onChange={e => setPublicationForm(previous => ({ ...previous, body: e.target.value }))} /></label><label>最终发布标签<input value={publicationForm.tags} onChange={e => setPublicationForm(previous => ({ ...previous, tags: e.target.value }))} /></label><Help>封面随选中的内容版本关联保存。若平台封面已更换，请先将实际封面存为内容版本再关联。</Help><button type="submit" className="primary">{busy ? "正在保存…" : "保存发布记录"}</button></fieldset></form></>}
      {detailTab === "metrics" && <><form className="cc-form cc-subform" onSubmit={event => submit(event, addMetrics)}><h3>录入数据记录</h3><Help>填写采集时看到的累计数据。未知指标留空；已确认没有的数据可填 0。</Help><fieldset disabled={busy || !detail.publications.length}>{publicationPicker}<div className="cc-form-row"><label>数据统计时间<input required type="datetime-local" value={metricForm.observed_at} onChange={e => setMetricForm(previous => ({ ...previous, observed_at: e.target.value }))} /></label><label>数据来源<select value={metricForm.source} onChange={e => setMetricForm(previous => ({ ...previous, source: e.target.value as "manual" | "export" }))}><option value="manual">平台后台手工记录</option><option value="export">平台导出数据补录</option></select></label></div><div className="cc-metric-inputs">{metricKeys.map(key => <label key={key}>{metricNames[key]}<input type="number" min="0" step="1" placeholder="未知留空" value={metricForm.values[key]} onChange={e => setMetricForm(previous => ({ ...previous, values: { ...previous.values, [key]: e.target.value } }))} /></label>)}</div><label>来源说明与备注<input maxLength={2000} value={metricForm.source_note} onChange={e => setMetricForm(previous => ({ ...previous, source_note: e.target.value }))} placeholder="例如：抖音创作者中心，10月2日导出表" /></label><button type="submit" className="primary">{busy ? "正在保存…" : "保存数据记录"}</button></fieldset></form>{!detail.publications.length && <button type="button" className="secondary" onClick={() => setDetailTab("publications")}>先关联已发布作品</button>}{selectedPublication && <><h3>当前平台作品</h3><PublicationCard outcomes={leadFeedback.data?.outcomes} stats={leadFeedback.data?.works} onAcquire={onAcquire} publication={selectedPublication} /><h3>数据采集历史</h3><div className="cc-snapshot-list">{detail.snapshots.filter(item => item.publication_id === publicationId).map(snapshot => <article key={snapshot.id}><div className="cc-snapshot-header"><strong>统计于 {timeText(snapshot.observed_at)}</strong><span>{snapshot.source === "export" ? "导出数据补录" : snapshot.source === "manual" ? "手工记录" : snapshot.source}</span></div><Metrics metrics={snapshot.metrics} /><p className="cc-help">保存于 {timeText(snapshot.collected_at)} · {snapshot.source_note || "未补充来源备注"}</p></article>)}</div>{!detail.snapshots.some(item => item.publication_id === publicationId) && <Help>这条平台作品的数据还待补充。</Help>}</>}</>}
      {detailTab === "comments" && <><form className="cc-form cc-subform" onSubmit={event => submit(event, addComment)}><h3>保存评论反馈</h3><Help>把平台评论中的问题和建议录入这里，积累下一轮选题依据。</Help><fieldset disabled={busy || !detail.publications.length}>{publicationPicker}<div className="cc-form-row"><label>评论作者（选填）<input maxLength={120} value={commentForm.author} onChange={e => setCommentForm(previous => ({ ...previous, author: e.target.value }))} /></label><label>评论时间<input required type="datetime-local" value={commentForm.observed_at} onChange={e => setCommentForm(previous => ({ ...previous, observed_at: e.target.value }))} /></label></div><label>评论正文<textarea required rows={4} maxLength={10000} value={commentForm.text} onChange={e => setCommentForm(previous => ({ ...previous, text: e.target.value }))} /></label><label>来源说明<input maxLength={2000} value={commentForm.source_note} onChange={e => setCommentForm(previous => ({ ...previous, source_note: e.target.value }))} placeholder="例如：小红书作品评论区" /></label><button type="submit" className="primary">{busy ? "正在保存…" : "保存评论反馈"}</button></fieldset></form>{!detail.publications.length && <button type="button" className="secondary" onClick={() => setDetailTab("publications")}>先关联已发布作品</button>}<h3>评论记录</h3><div className="cc-comments">{detail.comments.filter(item => item.publication_id === publicationId).map(comment => <article key={comment.id}><header><strong>{comment.author || "未记录作者"}</strong><time>{timeText(comment.observed_at)}</time></header><p>{comment.text}</p><small>{comment.source_note || "手工录入，未补充来源说明"}</small></article>)}</div>{!detail.comments.some(item => item.publication_id === publicationId) && <Help>尚未录入这条平台作品的评论。</Help>}</>}
    </>}</div></MediaDialog>}
    {modal === "import" && active && <ContentVideoImport key={userId} userId={userId} initial={versionImport ? detail?.item : undefined} onClose={closeModal} onAuthError={onAuthError} canContinue={!!onPrepareContent} onImported={async (item, next) => {
      setModal(null); selectedRef.current = item.id; setSelectedId(item.id); setDetail(null); setDetailTab("content");
      setNotice("视频已保存。"); await loadList(); if (next && onPrepareContent) { onPrepareContent(item.id); } else { await loadDetail(item.id); }
    }} />}
    {modal === "text" && active && <MediaDialog title="新建文字内容" onClose={closeModal}><form className="cc-form cc-import-form" onSubmit={event => submit(event, createItem)}>{feedback}<Help>保存文字内容，再关联制作结果或已发布作品。</Help><fieldset disabled={busy}><EditFields value={newEditor} onChange={setNewEditor} includeFormat /><div className="cc-actions"><button type="submit" className="primary">{busy ? "正在保存…" : "创建文字内容"}</button><button type="button" className="secondary" onClick={closeModal}>取消</button></div></fieldset></form></MediaDialog>}
    {active && coverPreview?.owner === userId && <ContentCoverViewer key={`${userId}:${coverPreview.initialUrl}`} images={coverPreview.images} initialUrl={coverPreview.initialUrl} onClose={() => setCoverPreview(null)} />}
  </section>;
}

function PublicationCard({ publication, onMetrics, onAcquire,stats,outcomes }: {outcomes?:Record<string,number[]>;stats?:Record<string,number[]>; onAcquire?: (source:ContentPublication)=>void; publication: ContentPublication; onMetrics?: () => void }) {
  const url = safeLink(publication.work_url);
  const key=publication.platform==="xhs"?"https://www.xiaohongshu.com/explore/":"https://www.douyin.com/video/";
  const work=key+(publication.work_id||url?.split(/[?#]/)[0].replace(/\/$/,"").split("/").pop());
  const counts=stats?.[work], actual=outcomes?.[work];
  return <article className="cc-publication-card"><header><div><strong>{platformNames[publication.platform] || publication.platform} · {publication.account_name || "账号未记录"}</strong><p>{publication.title}</p></div><span className="cc-badge">{publication.confirmation_source === "user_confirmation" ? "用户确认发布" : publication.source === "manual" ? "手动关联" : "工作台发布"}</span></header><div className="cc-publication-info"><span>{publication.confirmation_source === "user_confirmation" ? `确认时间：${timeText(publication.confirmed_at)}` : `发布时间：${timeText(publication.published_at)}`}</span><span>发布状态：{({ draft: "发布草稿", submitted: "已提交平台", processing: "平台处理中", succeeded: "已发布", published: "已发布", pending: "等待发布", running: "正在发布", failed: "发布失败", queued: "等待发布", completed: "已完成" } as Record<string, string>)[publication.status] || publication.status}</span>{publication.content_version_id && <span>已关联发布版本</span>}</div>{publication.cover_url && <details><summary>查看发布封面</summary><img className="cc-publication-cover" src={publication.cover_url} alt={`${publication.title}发布时使用的封面`} /></details>}<Metrics metrics={publication.latest_metrics} />{counts&&["douyin","xhs"].includes(publication.platform)&&<p>潜在咨询 {counts[0]}{actual&&<> · 确认咨询 {actual[0]} · 已预约 {actual[1]}</>} · 已跟进 {counts[1]} · 成交 {counts[2]}</p>}<div className="cc-publication-footer"><span>{publication.latest_observed_at ? `最近统计：${timeText(publication.latest_observed_at)}` : "数据待补 · 尚未记录统计时间"}</span><div>{onAcquire && ["douyin","xhs"].includes(publication.platform) && (url||publication.work_id) && <button type="button" className="text-button" onClick={()=>onAcquire(publication)}>查看获客</button>}{url && <a href={url} target="_blank" rel="noreferrer">查看平台作品 ↗</a>}{onMetrics && <button type="button" className="text-button" onClick={onMetrics}>录入数据</button>}</div></div></article>;
}
