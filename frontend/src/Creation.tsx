import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FormEvent, forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState, type SetStateAction } from "react";
import "./creation-benchmark-layout.css";
import {FrozenReviewForDraft} from "./EpisodeReviews";
import ContentVideoImport from "./ContentVideoImport";
import type { ContentItem } from "./content-center-api";
import ScriptEditor from "./generation/ScriptEditor";
import DocumentWritingPanel from "./generation/DocumentWritingPanel";
import type { WritingRun } from "./creation-writing-api";
import LocalAgentPanel from "./LocalAgent";
import { useConfirmDialog } from "./ConfirmDialog";
import { useLocalDraft, type DraftSaveStatus } from "./localDraft";
import {
  api,
  ApiError,
  BenchmarkReport,
  CreationData,
  CreationListItem,
  CreationRevision,
  MediaIntent,
  Workspace,
} from "./api";

const names: Record<CreationData["status"], string> = {
  awaiting_topics: "等待 WorkBuddy 提供选题",
  awaiting_selection: "请选择一个选题",
  awaiting_draft: "等待 WorkBuddy 写稿",
  draft: "稿件待确认",
  approved: "已确认 · 未发布",
};
const formatNames = { article: "图文", script: "口播稿" };
type Editor = {
  version: number;
  title: string;
  body: string;
  notes: string;
  source_refs: string[];
};
type NewCreationDraft = {
  sourcePlanVersion?: number;
  format: "article" | "script"; topic: string; brief: string; materialText: string;
  workspaceId: string; reportIds: string[]; pending?: { payload: string; id: string };
};
const blankCreation = (): NewCreationDraft => ({ format: "script", topic: "", brief: "", materialText: "", workspaceId: "", reportIds: [] });
const validStrings = (value: unknown): value is string[] => Array.isArray(value) && value.every(item => typeof item === "string");
function validCreationDraft(value: unknown): value is NewCreationDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as NewCreationDraft;
  return ["article", "script"].includes(draft.format) && [draft.topic, draft.brief, draft.materialText, draft.workspaceId].every(item => typeof item === "string") &&
    validStrings(draft.reportIds) && (draft.sourcePlanVersion === undefined || Number.isInteger(draft.sourcePlanVersion) && draft.sourcePlanVersion > 0) && (!draft.pending || typeof draft.pending.id === "string" && typeof draft.pending.payload === "string");
}
function validEditor(value: unknown): value is Editor | null {
  if (value === null) return true;
  if (!value || typeof value !== "object") return false;
  const draft = value as Editor;
  return Number.isInteger(draft.version) && draft.version > 0 && [draft.title, draft.body, draft.notes].every(item => typeof item === "string") && validStrings(draft.source_refs);
}
const blankEditor = () => null as Editor | null;
const blankLocation = () => ({ id: "", showCreate: true });
function validLocation(value: unknown): value is ReturnType<typeof blankLocation> {
  return !!value && typeof value === "object" && typeof (value as ReturnType<typeof blankLocation>).id === "string" && typeof (value as ReturnType<typeof blankLocation>).showCreate === "boolean";
}
type EditorCache = { id: string; get: () => Editor | null; write: (value: Editor) => boolean; clear: (expected?: Editor) => boolean };
// Key this slot by account + creation: useLocalDraft deliberately keeps one
// storage identity for the lifetime of its component.
const CreationEditorDraft = forwardRef<EditorCache, { userId: string; creationId: string; onStatus: (value: DraftSaveStatus) => void }>(function CreationEditorDraft({ userId, creationId, onStatus }, ref) {
  const cache = useLocalDraft({ userId, kind: `creation-editor:${creationId}`, initialValue: blankEditor, validate: validEditor });
  const current = useRef(cache); current.current = cache;
  const value = useRef(cache.value); value.current = cache.value;
  useImperativeHandle(ref, () => ({ id: creationId, get: () => value.current,
    write: next => { const snapshot = { ...next, source_refs: [...next.source_refs] }; value.current = snapshot; return current.current.update(snapshot); },
    clear: expected => { const cleared = current.current.discard("本机编辑草稿已清理。", expected); if (cleared) value.current = null; return cleared; },
  }), [creationId]);
  useEffect(() => { onStatus(cache.status); }, [cache.status, onStatus]);
  return null;
});
export type CreationOpenIntent = { token: string; creationId: string };
type ContextChange = {
  kind: "profile" | "plan" | "report";
  message: string;
};
function contextChanges(value: CreationData): ContextChange[] {
  return (
    value as CreationData & { context_changes?: ContextChange[] }
  ).context_changes || [];
}
function blocksTopicChoice(value: CreationData) {
  return value.is_context_stale;
}
function listItem(value: CreationData): CreationListItem {
  return {
    id: value.id,
    format: value.format,
    status: value.status,
    version: value.version,
    updated_at: value.updated_at,
    is_context_stale: value.is_context_stale,
    title:
      value.current_draft?.title ||
      value.selected_topic?.title ||
      value.brief.trim() ||
      "未命名创作",
    current_revision: value.current_draft?.number ?? null,
  };
}
function taskPrompt(task: CreationData) {
  const direction = task.selected_topic?.id === "user-topic"
    ? "这个任务已有用户明确指定的主题，请直接完成稿件，不要重新要求选题或对标。"
    : "按任务当前阶段完成选题或稿件并保存。";
  return `请使用 superip-content-creation Skill，通过 super-ip-workbench 连接器继续创作任务 ${task.id}。${direction}等待我在工作台选择和确认。`;
}
function warningText(value: string) {
  if (value === "plan_stale") return "旧运营计划已排除";
  if (value === "workspace_not_selected") return "有多个工作区，本次未指定";
  if (value.startsWith("report_stale:")) return "一份过时对标报告已排除";
  return value;
}
type CreationProps = {
  onOpenSettings?: () => void;
  startIntent?: { token: string; planVersion?: number; brief?: string } | null;
  onStartIntentHandled?: (token: string) => void;
  userId: string;
  active: boolean;
  openIntent?: CreationOpenIntent | null;
  onIntentHandled?: (token: string) => void;
  reportIntent: { reportId: string; token: string } | null;
  onReportIntentHandled: () => void;
  onNavigateBenchmarks: () => void;
  onPrepareRecording?: (contentId:string) => void;
  onCreateVideo: (intent: Omit<MediaIntent,"token"> & { creation_version: number }) => void;
  onAuthError: (error: unknown) => void;
};
export default function Creation(props: CreationProps) {
  return <CreationForUser key={props.userId} {...props} />;
}
function CreationForUser({
  userId,
  active,
  openIntent,
  onIntentHandled,
  onAuthError,
  reportIntent,
  onReportIntentHandled,
  onNavigateBenchmarks,
  onCreateVideo, onPrepareRecording,
  onOpenSettings,
  startIntent,
  onStartIntentHandled,
}: CreationProps) {
  const confirm = useConfirmDialog(active);
  const newDraft = useLocalDraft({ userId, kind: "creation-new", initialValue: blankCreation, validate: validCreationDraft });
  const location = useLocalDraft({ userId, kind: "creation-location", initialValue: blankLocation, validate: validLocation });
  const [items, setItems] = useState<CreationListItem[]>([]);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [reports, setReports] = useState<BenchmarkReport[]>([]);
  const [listLoading, setListLoading] = useState(true);
  const [listLoaded, setListLoaded] = useState(false);
  const [listError, setListError] = useScopedError();
  const [resourcesLoading, setResourcesLoading] = useState(true);
  const [workspacesLoaded, setWorkspacesLoaded] = useState(false);
  const [reportsLoaded, setReportsLoaded] = useState(false);
  const [workspaceError, setWorkspaceError] = useScopedError();
  const [reportsError, setReportsError] = useScopedError();
  const [baseReadRetry, setBaseReadRetry] = useState(0);
  const { format, topic, brief, materialText, workspaceId, reportIds } = newDraft.value;
  function updateNew<K extends keyof NewCreationDraft>(key: K, action: SetStateAction<NewCreationDraft[K]>) {
    newDraft.update(previous => ({ ...previous, [key]: typeof action === "function" ? (action as (value: NewCreationDraft[K]) => NewCreationDraft[K])(previous[key]) : action, pending: undefined }));
  }
  const setFormat = (value: SetStateAction<NewCreationDraft["format"]>) => updateNew("format", value);
  const setTopic = (value: SetStateAction<string>) => updateNew("topic", value);
  const setBrief = (value: SetStateAction<string>) => updateNew("brief", value);
  const setMaterialText = (value: SetStateAction<string>) => updateNew("materialText", value);
  const setWorkspaceId = (value: SetStateAction<string>) => updateNew("workspaceId", value);
  const setReportIds = (value: SetStateAction<string[]>) => updateNew("reportIds", value);
  const hasNewDraft = Boolean(topic || brief || materialText || workspaceId || reportIds.length || format !== "script");
  const [showCreate, setShowCreate] = useState(location.value.id ? location.value.showCreate : true);
  const [selected, setSelected] = useState(location.value.id);
  const [recording,setRecording]=useState<{item:ContentItem; version:number; revision:number}|null>(null);
  const [task, setTask] = useState<CreationData | null>(null);
  const [initialWritingRun, setInitialWritingRun] = useState<WritingRun | null>(null);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [history, setHistory] = useState<CreationRevision | null>(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [conflict, setConflict] = useState(false);
  const [editorDraftStatus, setEditorDraftStatus] = useState<DraftSaveStatus>({ state: "empty", message: "" });
  const editorCache = useRef<EditorCache | null>(null);
  const alive = useRef(false);
  const editRef = useRef<Editor | null>(null);
  const selectedRef = useRef(location.value.id);
  const busyRef = useRef(false);
  const sequence = useRef(0);
  const inFlightRead = useRef(0);
  const listReadSequence = useRef(0);
  const historySequence = useRef(0);
  const createRequest = useRef<{ payload: string; id: string } | null>(newDraft.value.pending || null);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const copyRef = useRef<HTMLTextAreaElement>(null);
  const topicRef = useRef<HTMLInputElement>(null);
  const handledIntent = useRef("");
  const dismissedIntent = useRef("");
  const reportIntentHandled = useRef(onReportIntentHandled);
  reportIntentHandled.current = onReportIntentHandled;
  const initialViewChosen = useRef(Boolean(location.value.id || hasNewDraft || openIntent));
  const handledOpenIntent = useRef("");
  const handledStartIntent = useRef("");
  useEffect(() => {
    if (!active || !startIntent || busy || handledStartIntent.current === startIntent.token) return;
    const request = startIntent;
    let cancelled = false;
    void (async () => {
      if ((request.planVersion || request.brief) && hasNewDraft && !await confirm({ title: request.planVersion ? "按计划新建草稿？" : "使用获客选题新建草稿？", message: "当前尚未提交的主题和要求将被替换，请先复制需要保留的内容。", confirmLabel: request.planVersion ? "按计划新建" : "按选题新建", cancelLabel: "继续已有草稿" })) {
        if (!cancelled) { handledStartIntent.current = request.token; setShowCreate(true); onStartIntentHandled?.(request.token); }
        return;
      }
      if (cancelled || !preserveEditorDraft()) return;
      if ((request.planVersion || request.brief) && !newDraft.update({ ...blankCreation(), topic: request.planVersion ? "" : request.brief || "", brief: request.planVersion ? request.brief || "" : "", sourcePlanVersion: request.planVersion })) return;
      handledStartIntent.current = request.token;
      initialViewChosen.current = true; setShowCreate(true); setNotice(""); setError("");
      onStartIntentHandled?.(request.token); requestAnimationFrame(() => topicRef.current?.focus());
    })();
    return () => { cancelled = true; };
  }, [active, startIntent?.token, busy]);
  const intentCallback = useRef(onIntentHandled); intentCallback.current = onIntentHandled;
  useEffect(() => { location.update(previous => previous.id === selected && previous.showCreate === showCreate ? previous : { id: selected, showCreate }); }, [selected, showCreate, location.update]);
  const taskConfirmation = useRef(new AbortController());
  useEffect(() => {
    const controller = new AbortController();
    taskConfirmation.current = controller;
    return () => controller.abort();
  }, [active, task?.id, task?.version]);
  useEffect(() => {
    if (!active || !reportIntent || handledIntent.current === reportIntent.token || dismissedIntent.current === reportIntent.token) return;
    if (busy) return;
    const controller = new AbortController();
    const applyReport = async () => {
      if (editRef.current || topic || brief || materialText) {
        const accepted = await confirm({
          title: "放弃未保存的修改？",
          message: "基于这份报告新建选题前，需要关闭当前编辑。",
          details: ["清空尚未提交的新建表单。", "关闭稿件编辑，未保存的修改会丢失。"],
          confirmLabel: "放弃修改",
          cancelLabel: "继续编辑",
          tone: "danger",
          signal: controller.signal,
        });
        if (controller.signal.aborted) return;
        if (!accepted) {
          dismissedIntent.current = reportIntent.token;
          return;
        }
      }
      if (controller.signal.aborted) return;
      if (!clearEditorDraft()) return;
      if (!newDraft.discard("已替换新建草稿。")) return;
      handledIntent.current = reportIntent.token;
      initialViewChosen.current = true;
      setEditing(null);
      historySequence.current++;
      setHistory(null);
      selectedRef.current = "";
      setSelected("");
      setTask(null);
      newDraft.update({ ...blankCreation(), reportIds: [reportIntent.reportId] });
      setShowCreate(true);
      setError("");
      setConflict(false);
      setNotice("已带入你选择的对标报告和已确认定位。确认下方依据后创建选题任务，无需重复介绍业务。");
      reportIntentHandled.current();
    };
    void applyReport();
    return () => controller.abort();
  // The parent callback/object may be recreated by unrelated shell updates.
  // Only a changed intent, editing context, or page lifecycle cancels this decision.
  }, [active, reportIntent?.token, reportIntent?.reportId, busy, topic, brief, materialText, confirm]);
  const fail = useCallback(
    (failure: unknown) => {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        onAuthError(failure);
        return;
      }
      if (
        failure instanceof ApiError &&
        failure.status === 409 &&
        editRef.current
      )
        setConflict(true);
      setError(
        failure instanceof ApiError && failure.code === "profile_required"
          ? "没有明确主题时，请先到「我的 IP」确认档案；也可以直接填写这次想写的主题。"
          : failure instanceof ApiError && failure.code === "benchmark_required"
            ? "请先确认 IP，并选择至少一份结合当前定位的对标分析报告，再策划选题。"
          : failure instanceof ApiError && failure.code === "benchmark_stale"
            ? "所选报告依据已变化。请重新分析后选择有效报告，本次没有创建任务。"
          : failure instanceof ApiError && failure.code === "context_stale"
            ? "本任务依据已变化，请查看具体原因并按最新依据新建任务。只有定位或对标来源变化时才需要更新对标分析；已有内容仍保留。"
          : failure instanceof Error
            ? failure.message
            : "操作未完成，请重试。",
      );
    },
    [onAuthError],
  );
  const updateList = useCallback(async () => {
    const request = ++listReadSequence.current;
    setListLoading(true);
    setListError("");
    try {
      const value = await api<{ items: CreationListItem[] }>("/creations");
      if (alive.current && request === listReadSequence.current) {
        setItems(value.items);
        setListLoaded(true);
      }
    } catch (failure) {
      if (alive.current && request === listReadSequence.current) {
        setListError(failure instanceof Error ? failure : "无法读取创作列表，请重试。");
        if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure);
      }
      throw failure;
    } finally {
      if (alive.current && request === listReadSequence.current) setListLoading(false);
    }
  }, [fail]);
  const loadTask = useCallback(
    async (id: string, silent = false) => {
      if (silent && inFlightRead.current) return;
      const seq = ++sequence.current;
      inFlightRead.current = seq;
      if (!silent) setLoading(true);
      try {
        const result = await api<{ creation: CreationData }>(
          `/creations/${encodeURIComponent(id)}`,
        );
        if (
          !alive.current ||
          seq !== sequence.current ||
          selectedRef.current !== id ||
          editRef.current
        )
          return;
        setTask(result.creation);
        const savedEditor = editorCache.current?.id === id ? editorCache.current.get() : null;
        if (savedEditor) {
          setEditing(savedEditor, false);
          setConflict(savedEditor.version !== result.creation.version);
          setNotice(savedEditor.version === result.creation.version
            ? "已恢复这份稿件的本机编辑草稿；保存后才会形成新的稿件版本。"
            : "已恢复本机编辑草稿，但服务器稿件版本已变化。你的文字仍保留，请核对后处理，暂不覆盖新版。");
        }
        setItems((current) =>
          current.map((item) =>
            item.id === result.creation.id ? listItem(result.creation) : item,
          ),
        );
      } catch (failure) {
        if (seq === sequence.current && selectedRef.current === id)
          fail(failure);
      } finally {
        if (inFlightRead.current === seq) inFlightRead.current = 0;
        if (alive.current && seq === sequence.current) setLoading(false);
      }
    },
    [fail],
  );
  useEffect(() => {
    alive.current = true;
    const startDirect = () => {
      initialViewChosen.current = true;
      setShowCreate(true);
      setError("");
      setNotice("填写已有主题即可直接创建写稿任务；只有想让 WorkBuddy 推荐选题时才需要选择对标报告。");
      window.setTimeout(() => topicRef.current?.focus(), 0);
    };
    window.addEventListener("superip:direct-creation", startDirect);
    return () => {
      alive.current = false;
      sequence.current++;
      listReadSequence.current++;
      historySequence.current++;
      window.removeEventListener("superip:direct-creation", startDirect);
    };
  }, []);
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    const listRequest = ++listReadSequence.current;
    setListLoading(true);
    setListError("");
    setResourcesLoading(true);
    setWorkspaceError("");
    setReportsError("");
    void Promise.allSettled([
      api<{ items: CreationListItem[] }>("/creations"),
      api<{ items: Workspace[] }>("/workspaces"),
      api<{ items: BenchmarkReport[] }>("/benchmarks/reports"),
    ]).then((results) => {
      if (!alive.current || cancelled) return;
      if (listRequest === listReadSequence.current && results[0].status === "fulfilled") {
        const available = results[0].value.items;
        setItems(available);
        setListLoaded(true);
        if (!initialViewChosen.current) {
          initialViewChosen.current = true;
          if (available.length && !reportIntent && !openIntent) {
            selectedRef.current = available[0].id;
            setSelected(available[0].id);
            setShowCreate(false);
          }
        }
      }
      else if (listRequest === listReadSequence.current && results[0].status === "rejected") {
        const failure = results[0].reason;
        setListError(failure instanceof Error ? failure : "无法读取创作列表，请重试。");
        if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure);
      }
      if (listRequest === listReadSequence.current) setListLoading(false);
      if (results[1].status === "fulfilled") {
        setWorkspaces(results[1].value.items);
        setWorkspacesLoaded(true);
      } else {
        const failure = results[1].reason;
        setWorkspaceError(failure instanceof Error ? failure : "无法读取工作区，请重试。");
        if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure);
      }
      if (results[2].status === "fulfilled") {
        setReports(results[2].value.items);
        setReportsLoaded(true);
      } else {
        const failure = results[2].reason;
        setReportsError(failure instanceof Error ? failure : "无法读取对标报告，请重试。");
        if (failure instanceof ApiError && isAuthenticationError(failure)) fail(failure);
      }
      setResourcesLoading(false);
    });
    return () => {
      cancelled = true;
    };
  }, [active, fail, baseReadRetry]);
  useEffect(() => {
    if (!active || !selected || editor || busy) return;
    void loadTask(selected);
    const timer = setInterval(() => {
      if (!editRef.current && !busyRef.current) void loadTask(selected, true);
    }, 5000);
    return () => {
      clearInterval(timer);
      sequence.current++;
    };
  }, [active, selected, editor !== null, busy, loadTask]);
  function setEditing(value: Editor | null, persist = true) {
    sequence.current++;
    if (value && persist && editorCache.current?.id === selectedRef.current) editorCache.current.write(value);
    editRef.current = value;
    setEditor(value);
    setLoading(false);
  }
  function clearEditorDraft(expected = editRef.current) {
    if (!expected) return true;
    if (editorCache.current?.id !== selectedRef.current || !editorCache.current.clear(expected)) {
      setError("本机编辑草稿已有变化，当前输入仍保留。请先复制当前编辑，再刷新核对另一窗口的草稿。");
      return false;
    }
    setEditing(null, false);
    return true;
  }
  function preserveEditorDraft() {
    if (!editRef.current) return true;
    if (editorCache.current?.id === selectedRef.current && editorCache.current.write(editRef.current)) return true;
    setError("编辑草稿尚未成功保存在本机，已留在当前窗口。请先保存稿件或复制当前编辑，再切换任务。");
    return false;
  }
  async function switchTask(id: string) {
    if (id === selected && !showCreate) return;
    if (
      editRef.current &&
      !await confirm({
        title: "保留草稿并切换任务？",
        message: "当前稿件的编辑草稿会保留在本机，重新打开时可继续。切换不会提交或确认这些修改。",
        confirmLabel: "保留草稿并切换",
        cancelLabel: "继续编辑",
      })
    )
      return;
    if (!preserveEditorDraft()) return;
    setEditing(null);
    historySequence.current++;
    setHistory(null);
    setConflict(false);
    setError("");
    setNotice("");
    selectedRef.current = id;
    setSelected(id);
    setTask(null);
    setShowCreate(false);
    if (selected === id) void loadTask(id);
  }
  useEffect(() => {
    if (!active || !openIntent || busy || handledOpenIntent.current === openIntent.token) return;
    const controller = new AbortController();
    const target = openIntent;
    void (async () => {
      if (target.creationId !== selectedRef.current || showCreate) {
        if (editRef.current || editorCache.current?.get() || showCreate && hasNewDraft) {
          if (!await confirm({ title: "保留草稿并打开指定稿件？",
            message: "当前未提交的输入将保留为本机草稿。打开指定稿件不会覆盖或提交这些修改。",
            confirmLabel: "保留草稿并打开", cancelLabel: "继续当前编辑", signal: controller.signal })) {
            if (!controller.signal.aborted) { handledOpenIntent.current = target.token; intentCallback.current?.(target.token); }
            return;
          }
        }
        if (controller.signal.aborted) return;
        if (!preserveEditorDraft() || showCreate && hasNewDraft && !newDraft.update(value => ({ ...value }))) {
          handledOpenIntent.current = target.token; intentCallback.current?.(target.token);
          return;
        }
        initialViewChosen.current = true;
        setEditing(null, false); setHistory(null); historySequence.current++;
        setConflict(false); setError(""); setNotice("");
        selectedRef.current = target.creationId; setSelected(target.creationId);
        setTask(null); setShowCreate(false);
        if (selected === target.creationId) void loadTask(target.creationId);
      }
      handledOpenIntent.current = target.token;
      intentCallback.current?.(target.token);
    })();
    return () => controller.abort();
  }, [active, openIntent?.token, openIntent?.creationId, busy, confirm, loadTask]);
  function working(value: boolean) {
    busyRef.current = value;
    setBusy(value);
  }
  async function carrySelectedTopic() {
    if (!task?.selected_topic) return;
    const hasFormInput = !!(topic.trim() || brief.trim() || materialText.trim() || reportIds.length > 0);
    if (hasFormInput || editRef.current) {
      const signal = taskConfirmation.current.signal;
      if (!await confirm({
        title: "放弃未保存的修改？",
        message: "带入当前主题后，将开始填写新的创作任务。",
        details: [
          ...(hasFormInput ? ["替换尚未提交的新建表单。"] : []),
          ...(editRef.current ? ["关闭稿件编辑，未保存的修改会丢失。"] : []),
        ],
        confirmLabel: "放弃修改",
        cancelLabel: "继续编辑",
        tone: "danger",
        signal,
      }) || signal.aborted) return;
    }
    if (!clearEditorDraft()) return;
    if (!newDraft.discard("已替换新建草稿。")) return;
    historySequence.current++;
    setHistory(null);
    newDraft.update({ ...blankCreation(), format: task.format, topic: task.selected_topic.title });
    setShowCreate(true);
    setError("");
    setConflict(false);
    setNotice(
      "已把当前主题带入新建表单，请核对后生成正文；旧任务的计划和对标报告不会自动带入。",
    );
  }
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busyRef.current || newDraft.status.state === "conflict") return;
    if (
      editRef.current &&
      !await confirm({
        title: "放弃未保存的修改？",
        message: "创建新任务会关闭当前稿件编辑，未保存的修改会丢失。",
        confirmLabel: "放弃修改",
        cancelLabel: "继续编辑",
        tone: "danger",
      })
    )
      return;
    if (!topic.trim() && !reportIds.length) {
      setError("请先选择一份基于已确认定位的对标分析报告，再让 WorkBuddy 策划选题。");
      return;
    }
    if (!preserveEditorDraft()) return;
    const payload = JSON.stringify({
      format,
      topic,
      brief,
      material_text: materialText,
      workspace_id: workspaceId || null,
      report_ids: reportIds,
      ...(newDraft.value.sourcePlanVersion ? { expected_plan_version: newDraft.value.sourcePlanVersion } : {}),
    });
    if (createRequest.current?.payload !== payload)
      createRequest.current = { payload, id: crypto.randomUUID() };
    const submittedDraft = { ...newDraft.value, pending: createRequest.current };
    if (!newDraft.update(submittedDraft)) return;
    working(true);
    setError("");
    setNotice("");
    sequence.current++;
    try {
      const result = await api<{ creation: CreationData; writing_run?: WritingRun; writing_error?: string }>(topic.trim() ? "/creations-and-writing" : "/creations", {
        method: "POST",
        body: JSON.stringify({
          ...JSON.parse(payload),
          request_id: createRequest.current.id,
        }),
      });
      if (!alive.current) return;
      newDraft.discard("新建输入已创建为任务，本机表单草稿已清理。", submittedDraft);
      createRequest.current = null;
      setEditing(null);
      historySequence.current++;
      setHistory(null);
      setConflict(false);
      selectedRef.current = result.creation.id;
      setSelected(result.creation.id);
      setTask(result.creation);
      setInitialWritingRun(result.writing_run || null);
      setShowCreate(false);
      setNotice(
        topic.trim()
          ? result.writing_error || ""
          : "新的选题任务已创建，等待 WorkBuddy 基于所选报告策划选题。请复制下方指令；页面没有自行开始生成。",
      );
      await updateList();
    } catch (failure) {
      fail(failure);
    } finally {
      if (alive.current) working(false);
    }
  }
  async function mutate(
    path: string,
    method: string,
    body: unknown,
    message: string,
  ) {
    if (!task || busyRef.current) return;
    const id = task.id;
    working(true);
    setError("");
    setNotice("");
    sequence.current++;
    try {
      const result = await api<{ creation: CreationData }>(
        `/creations/${encodeURIComponent(id)}${path}`,
        { method, body: JSON.stringify(body) },
      );
      if (!alive.current || selectedRef.current !== id) return;
      if (!clearEditorDraft()) {
        setTask(result.creation); setConflict(true);
        setNotice("服务器已保存本次操作；本机草稿期间发生变化，已保留待核对。");
        await updateList();
        return;
      }
      setEditing(null, false);
      setConflict(false);
      setTask(result.creation);
      setNotice(message);
      await updateList();
    } catch (failure) {
      fail(failure);
    } finally {
      if (alive.current) working(false);
    }
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editor || conflict || editorDraftStatus.state === "conflict") return;
    await mutate(
      "/draft",
      "PUT",
      {
        expected_version: editor.version,
        title: editor.title,
        body: editor.body,
        notes: editor.notes,
        source_refs: editor.source_refs,
      },
      "已保存为新的待确认版本，旧版本仍可查看。",
    );
  }
  async function loadHistory(number: number) {
    if (!task) return;
    const id = task.id,
      seq = ++historySequence.current;
    try {
      const result = await api<{ revision: CreationRevision }>(
        `/creations/${encodeURIComponent(id)}/revisions/${number}`,
      );
      if (
        alive.current &&
        selectedRef.current === id &&
        historySequence.current === seq
      )
        setHistory(result.revision);
    } catch (failure) {
      if (historySequence.current === seq) fail(failure);
    }
  }
  async function copy(text: string, prompt = false) {
    try {
      await navigator.clipboard.writeText(text);
      if (alive.current)
        setNotice(
          prompt
            ? "执行指令已复制，请在 WorkBuddy 启用工作台连接器并发送。"
            : "稿件已复制，可粘贴到你的编辑工具。",
        );
    } catch {
      if (prompt) {
        promptRef.current?.closest("details")?.setAttribute("open", "");
        promptRef.current?.focus();
        promptRef.current?.select();
      } else {
        if (copyRef.current) {
          copyRef.current.value = text;
          copyRef.current.hidden = false;
          copyRef.current.focus();
          copyRef.current.select();
        }
      }
      if (alive.current) setNotice("请在已选中的文本框按 Ctrl+C 复制。");
    }
  }
  const draft = task?.current_draft;
  const directTopic = !!topic.trim();
  const taskChanges = task ? contextChanges(task) : [];
  const topicChoiceBlocked = task ? blocksTopicChoice(task) : false;
  return (
    <div className="creation-page">
      {active && recording && <ContentVideoImport userId={userId} initial={recording.item} recording={recording} canContinue={Boolean(onPrepareRecording)} onAuthError={onAuthError} onClose={()=>setRecording(null)} onImported={async(item,next)=>{setRecording(null);setNotice("真人成片已关联到这份口播稿。");if(next)onPrepareRecording?.(item.id);}}/>}
      {selected && <CreationEditorDraft key={`${userId}:${selected}`} ref={editorCache} userId={userId} creationId={selected} onStatus={setEditorDraftStatus} />}
      <div className="page-heading">
        <div>
          <h1>开始创作</h1>
          <p className="muted">
            输入主题开始写稿，或选择对标报告策划选题。
          </p>
        </div>
        <div className="page-actions">
        <LocalAgentPanel scene="creation" contextId={selected} active={active} onAuthError={onAuthError} />
        {selected && <button
          className="secondary"
          disabled={busy}
          onClick={() => setShowCreate((value) => !value)}
        >
          {showCreate ? "返回当前任务" : "新建创作"}
        </button>}
        </div>
      </div>
      {error && (
        <div role="alert" className="alert error">
          {error}
        </div>
      )}
      {notice && (
        <div role="status" className="alert notice">
          {notice}
        </div>
      )}
      <div className="creation-layout">
        <aside className="panel creation-task-list" data-empty={listLoaded && !listLoading && !listError && !items.length} aria-busy={listLoading}>
          <div className="list-heading">
            <h2>最近创作 {listLoaded && !listLoading && !listError && <span className="count">{items.length}</span>}</h2>
            <button className="text-button" disabled={busy || listLoading} onClick={() => void updateList().catch(() => {})}>{listLoading ? "读取中…" : "刷新"}</button>
          </div>
          <button className={showCreate ? "secondary creation-new-task active" : "secondary creation-new-task"} disabled={busy} onClick={() => { initialViewChosen.current = true; setShowCreate(true); }}>＋ 新建创作</button>
          {listLoading && <p className="muted" role="status">{listLoaded ? "正在刷新创作列表…" : "正在读取创作列表…"}</p>}
          {listError && <div role="alert"><p className="muted">创作列表读取失败：{listError}{items.length > 0 ? " 已保留上次读取的列表。" : ""}</p><button type="button" className="text-button" disabled={busy || listLoading} onClick={() => { if (listLoaded) void updateList().catch(() => {}); else setBaseReadRetry(value => value + 1); }}>重试读取创作</button></div>}
          {listLoaded && !listLoading && !listError && !items.length && <div className="creation-list-empty"><p className="muted">还没有创作任务。创建后的选题、稿件和历史版本会保存在这里。</p></div>}
          <div className="creation-task-scroll">
          {items.map((item) => (
            <button className={`creation-task-item ${item.id === selected && !showCreate ? "selected" : ""}`} key={item.id} disabled={busy} onClick={() => switchTask(item.id)} data-creation-id={item.id} aria-current={item.id === selected && !showCreate ? "true" : undefined}>
              <strong>{item.title}</strong>
              <small>{formatNames[item.format]} · {names[item.status]}</small>
              {item.is_context_stale && <small>创作依据已变化</small>}
            </button>
          ))}
          </div>
        </aside>
        <div className="creation-main">
      <section className="panel ip-editor creation-new" hidden={!showCreate}>
        <div className="creation-new-heading">
        <div>
        <h2>这次想创作什么？</h2>
        <p className="muted creation-form-intro">
          {directTopic
            ? "按你填写的主题生成候选正文；对标报告可选。"
            : reportIds.length ? `已选择 ${reportIds.length} 份报告，将先创建选题任务。` : "填写一个主题即可开始；还没确定方向时，可以从对标报告中策划选题。"}
        </p>
        </div>
        <button className="primary" type="submit" form="creation-new-form" disabled={busy || newDraft.status.state === "conflict" || (!directTopic && !reportIds.length)}>
          {busy
            ? "正在保存…"
            : directTopic
              ? format === "script" ? "生成口播稿" : "生成文章"
              : reportIds.length ? "基于所选报告创建选题任务" : "先填写主题或选择报告"}
        </button>
        </div>
        <p className={newDraft.status.state === "error" || newDraft.status.state === "conflict" ? "alert error" : "footnote"} role="status">
          {newDraft.status.state === "empty" ? "新建输入会自动保存在本机；创建任务后清理这份表单草稿。" : newDraft.status.message}
        </p>
        {hasNewDraft && <button type="button" className="text-button" disabled={busy} onClick={async () => {
          if (await confirm({ title: "清空新建草稿？", message: "将清空这次尚未提交的主题、形式、要求和资料。已创建的任务不受影响。", confirmLabel: "清空草稿", cancelLabel: "继续填写", tone: "danger" })) {
            if (newDraft.discard("新建草稿已清空。")) createRequest.current = null;
          }
        }}>清空新建草稿</button>}
        {(newDraft.status.state === "conflict" || newDraft.status.state === "error") && <button type="button" className="secondary" disabled={busy} onClick={async () => {
          if (await confirm({ title: "重新读取本机草稿？", message: "会替换当前窗口的新建输入，请先复制需要保留的文字。", confirmLabel: "重新读取", cancelLabel: "保留当前输入" })) newDraft.reload();
        }}>重新读取本机草稿</button>}
        {newDraft.value.sourcePlanVersion && <p className="footnote">依据已确认计划第 {newDraft.value.sourcePlanVersion} 版<button type="button" className="text-button" disabled={busy} onClick={() => newDraft.update(previous => ({ ...previous, sourcePlanVersion: undefined, pending: undefined }))}>移除计划关联</button></p>}
        <form id="creation-new-form" onSubmit={create} onChangeCapture={() => { initialViewChosen.current = true; }}>
          <fieldset className="ip-fieldset" disabled={busy}>
            <div className="ip-form-grid">
              <div className="ip-wide creation-topic-field">
                <label htmlFor="creation-topic">已有主题（可选）</label>
                <input
                  id="creation-topic"
                  ref={topicRef}
                  value={topic}
                  onChange={(e) => setTopic(e.target.value)}
                  placeholder="例如：小企业如何开始用 AI"
                />
              </div>
              <div>
                <label htmlFor="creation-format">内容形式</label>
                <select
                  id="creation-format"
                  value={format}
                  onChange={(e) =>
                    setFormat(e.target.value as "article" | "script")
                  }
                >
                  <option value="article">图文</option>
                  <option value="script">口播稿</option>
                </select>
              </div>
              <div>
                <label htmlFor="creation-workspace">关联工作区（可选）</label>
                <select
                  id="creation-workspace"
                  value={workspaceId}
                  disabled={!workspacesLoaded && (resourcesLoading || !!workspaceError)}
                  onChange={(e) => setWorkspaceId(e.target.value)}
                >
                  <option value="">{!workspacesLoaded && resourcesLoading ? "正在读取工作区…" : !workspacesLoaded && workspaceError ? "工作区暂不可用" : "不关联工作区"}</option>
                  {workspaces.map((value) => (
                    <option key={value.id} value={value.id}>
                      {value.name}
                    </option>
                  ))}
                </select>
                {workspaceError && <div role="alert"><p className="footnote">工作区读取失败：{workspaceError}</p><button type="button" className="text-button" disabled={resourcesLoading} onClick={() => setBaseReadRetry(value => value + 1)}>重试读取工作区</button></div>}
              </div>
              <div className="ip-wide">
                <label htmlFor="creation-brief">这次的要求（可选）</label>
                <textarea
                  id="creation-brief"
                  rows={2}
                  value={brief}
                  onChange={(e) => setBrief(e.target.value)}
                  placeholder="读者、篇幅、想表达的观点，或希望避免的内容"
                />
              </div>
              <details className="ip-wide creation-material-details">
                <summary>补充已有资料{materialText.trim() ? " · 已填写" : "（可选）"}</summary>
                <label htmlFor="creation-material">已有资料（可选）</label>
                <textarea
                  id="creation-material"
                  rows={3}
                  value={materialText}
                  onChange={(e) => setMaterialText(e.target.value)}
                  placeholder="粘贴真实案例、原文、数据及来源，未知信息可以留空"
                />
              </details>
            </div>
            <details className="creation-report-picker" open={!topic.trim() || reportIds.length > 0}>
              <summary>{directTopic ? "参考对标报告（可选）" : "还没确定主题？从对标报告策划选题"}{reportIds.length > 0 ? ` · 已选 ${reportIds.length} 份` : ""}</summary>
              <p className="footnote">
                让 WorkBuddy 推荐选题前，请选择基于已确认定位的有效报告。已有明确主题时可直接写稿；只使用你明确选中的依据。
              </p>
              {resourcesLoading && <p className="muted" role="status">{reportsLoaded ? "正在刷新对标报告…" : "正在读取对标报告…"}</p>}
              {reportsError && <div role="alert"><p className="muted">对标报告读取失败：{reportsError}{reports.length > 0 ? " 已保留上次读取的报告。" : ""}</p><button type="button" className="text-button" disabled={resourcesLoading} onClick={() => setBaseReadRetry(value => value + 1)}>重试读取报告</button></div>}
              {reports.length ? (
                reports.map((report) => (
                  <label className="creation-checkbox" key={report.id}>
                    <input
                      type="checkbox"
                      checked={reportIds.includes(report.id)}
                      disabled={
                        !reportIds.includes(report.id) &&
                        (report.is_stale || (!topic.trim() && !report.profile_version) || reportIds.length >= 5)
                      }
                      onChange={(e) =>
                        setReportIds((values) =>
                          e.target.checked
                            ? [...values, report.id]
                            : values.filter((value) => value !== report.id),
                        )
                      }
                    />
                    <span>
                      {report.summary.slice(0, 100)}{" "}
                      {report.is_stale ? "（需重新分析）" : !report.profile_version ? "（未结合 IP 定位）" : ""}
                      <small>
                        {new Date(report.created_at).toLocaleString()}
                      </small>
                    </span>
                  </label>
                ))
              ) : reportsLoaded && !resourcesLoading && !reportsError ? (
                <p className="muted">暂无对标报告。可先填写主题直接写稿，或去收集并分析参考账号。</p>
              ) : null}
              <button type="button" className="text-button" onClick={onNavigateBenchmarks}>前往寻找与分析对标</button>
            </details>
          </fieldset>
        </form>
      </section>
          {loading && !task && !showCreate && <p role="status">正在读取创作任务…</p>}
          {!selected && !showCreate && (
            <section className="panel empty-state">
              <h3>创建任务，或打开一篇已有创作</h3>
              <p>稿件和历史版本保存在工作台，不修改原内容目录。</p>
            </section>
          )}
          {task && !showCreate && (
            <>
              <section
                className="panel creation-detail"
                data-open-creation-id={task.id}
              >
                {task.episode_review_id&&<FrozenReviewForDraft key={task.id} id={task.episode_review_id} fail={fail}/>}
                <div className="discovery-heading">
                  <div>
                    <h2>{task.selected_topic?.title || "等待合适的选题"}</h2>
                    <span className="status-tag">{names[task.status]}</span>
                  </div>
                  <button
                    className="secondary"
                    disabled={busy || loading || !!editor}
                    onClick={() => void loadTask(task.id)}
                  >
                    刷新创作结果
                  </button>
                </div>
                <p className="footnote">
                  {formatNames[task.format]} · 任务版本 {task.version}
                </p>
                {task.is_context_stale && (
                  <div className="alert notice creation-context-changes" role="status">
                    <strong>创建依据有变化，已保存的历史内容没有改动。</strong>
                    {taskChanges.length ? (
                      <ul>
                        {taskChanges.map((change, index) => (
                          <li key={`${change.kind}-${index}`} data-context-change={change.kind}>
                            {change.message}
                          </li>
                        ))}
                      </ul>
                    ) : (
                      <p>定位或参考资料已有更新。旧任务保留原有资料；重新策划选题前请刷新定位和对标来源。</p>
                    )}
                  </div>
                )}
                <details>
                  <summary>本次创作依据与材料</summary>
                  <p className="footnote">任务编号：{task.id}</p>
                  <p className="footnote">
                    IP 版本 {task.context_snapshot.versions.profile} · 计划版本{" "}
                    {task.context_snapshot.versions.plan} ·{" "}
                    {task.context_snapshot.workspace?.name || "未关联工作区"} ·{" "}
                    {task.context_snapshot.reports.length} 份对标报告
                  </p>
                  {!!task.context_snapshot.missing.length && (
                    <p className="muted">
                      尚未提供：
                      {task.context_snapshot.missing
                        .map((value) =>
                          value === "profile"
                            ? "正式 IP 档案"
                            : value === "plan"
                              ? "有效运营计划"
                              : value,
                        )
                        .join("、")}
                      。可围绕明确主题继续，关键缺口由 WorkBuddy 补问。
                    </p>
                  )}
                  {task.context_snapshot.warnings.map((value, index) => (
                    <p className="muted" key={index}>
                      {warningText(value)}
                    </p>
                  ))}
                  {task.materials.map((value) => (
                    <details key={value.id}>
                      <summary>{value.title}</summary>
                      <p className="ip-summary">{value.text}</p>
                      {value.url && (
                        <p className="footnote">来源：{value.url}</p>
                      )}
                    </details>
                  ))}
                </details>
                {task.selected_topic && (
                  <div className="creation-reuse-topic">
                    <button
                      className="secondary"
                      type="button"
                      disabled={busy}
                      onClick={carrySelectedTopic}
                    >
                      用这个主题新建写稿任务
                    </button>
                    <span className="footnote">
                      只带入主题，核对后再明确创建；不会改动当前任务或自动沿用旧计划、旧报告。
                    </span>
                  </div>
                )}
                {!editor && task.status !== "awaiting_selection" && (
                  <details
                    className="creation-execution"
                    open={
                      task.status === "awaiting_topics" ||
                      undefined
                    }
                  >
                    <summary>
                      {task.selected_topic ? "更多写稿方式" : "使用 WorkBuddy 推荐选题"}
                    </summary>
                    <p className="muted">
                      {task.status === "awaiting_topics"
                        ? "把执行指令发给 WorkBuddy，先根据已选报告生成候选选题。"
                        : task.selected_topic?.id === "user-topic"
                        ? "这个任务使用你直接填写的主题，WorkBuddy 应直接写稿，无需重新做选题或对标。"
                        : "这个任务按已选择的选题继续写稿。"}
                      结果保存后会自动显示在这里，编辑期间会保留你的输入。
                    </p>
                    <details className="creation-prompt-details">
                    <summary>查看创作指令</summary>
                    <label htmlFor="creation-prompt">创作执行指令</label>
                    <textarea
                      id="creation-prompt"
                      className="ip-prompt"
                      ref={promptRef}
                      rows={2}
                      value={taskPrompt(task)}
                      readOnly
                    />
                    </details>
                    <div className="ip-actions">
                      <button
                        className="secondary"
                        onClick={() => void copy(taskPrompt(task), true)}
                      >
                        复制创作指令
                      </button>
                    </div>
                  </details>
                )}
              </section>
              {task.selected_topic && <DocumentWritingPanel key={task.id} userId={userId} creation={task} active={active}
                initialRun={initialWritingRun?.creation_id === task.id ? initialWritingRun : null}
                blocked={busy || loading || conflict} dirty={!!editor}
                onBusyChange={working} onOpenSettings={onOpenSettings} onAuthError={onAuthError}
                onRecover={text => {
                  if (!alive.current || selectedRef.current !== task.id || conflict) return;
                  const source = task.current_draft;
                  setEditing({ version: task.version, title: source?.title || task.selected_topic?.title || "我的稿件", body: text,
                    notes: source?.notes || "", source_refs: source?.source_refs || task.materials.map(item => "material:" + item.id) });
                }}
                onApplied={async action => {
                  if (!alive.current || selectedRef.current !== task.id) return;
                  if (action === "discard") return;
                  if (!clearEditorDraft()) { setConflict(true); return; }
                  setConflict(false); await loadTask(task.id); await updateList();
                }} />}
              {task.status === "awaiting_selection" && (
                <section className="creation-topics">
                  <h2>选一个方向，继续写稿</h2>
                  {task.topics.map((value) => (
                    <article
                      className="panel ip-draft"
                      key={value.id}
                      data-topic-id={value.id}
                    >
                      <h3>{value.title}</h3>
                      <p className="ip-summary">
                        <strong>自己的切入角度：</strong>
                        {value.angle}
                      </p>
                      <p className="ip-summary">
                        <strong>与自身业务的关联：</strong>
                        {value.reason}
                      </p>
                      <p className="ip-summary">
                        <strong>需要的资料：</strong>
                        {value.materials_needed || "暂未列出额外资料"}
                      </p>
                      <p className="footnote">对标依据：{(value.source_refs || []).filter((ref) => ref.startsWith("report:")).map((ref) => task.context_snapshot.reports.find((report) => report.id === ref.slice(7))?.summary.slice(0, 100) || "报告不可用").join("；") || "旧选题未记录逐条来源，请先核实依据。"}</p>
                      <button
                        className="primary"
                        disabled={busy || loading || topicChoiceBlocked}
                        onClick={() =>
                          void mutate(
                            "/select-topic",
                            "POST",
                            {
                              expected_version: task.version,
                              topic_id: value.id,
                            },
                            "选题已确定，请复制写稿指令发给 WorkBuddy。",
                          )
                        }
                      >
                        选这个题目
                      </button>
                    </article>
                  ))}
                </section>
              )}
              {draft && !editor && (
                <section className="panel creation-detail creation-draft">
                  <div className="discovery-heading">
                    <h2>{draft.title}</h2>
                    <span className="status-tag">稿件版本 {draft.number}</span>
                  </div>
                  <p className="footnote">
                    {draft.actor === "user" ? "你的修改" : "WorkBuddy 提交"} ·{" "}
                    {new Date(draft.created_at).toLocaleString()}
                    {task.approved_revision !== null
                      ? ` · 已确认版本 ${task.approved_revision}`
                      : " · 尚未确认"}
                  </p>
                  <pre className="creation-body">{draft.body}</pre>
                  {draft.notes && (
                    <details>
                      <summary>来源、假设与说明</summary>
                      <p className="ip-summary">{draft.notes}</p>
                    </details>
                  )}
                  <div className="ip-actions">
                    {task.format === "script" && task.approved_revision === draft.number && <button className="primary" disabled={busy} onClick={() => onCreateVideo({creation_id:task.id,creation_version:task.version,revision:draft.number,script:draft.body,title:draft.title})}>制作数字人视频</button>}
                    {task.format==="script" && task.approved_revision===draft.number && <button className="secondary" disabled={busy} onClick={async()=>{
                      try {
                        const {item}=await api<{item:ContentItem}>("/content-center/creations/"+encodeURIComponent(task.id)+"/recording?version="+task.version+"&revision="+draft.number);
                        if(alive.current && selectedRef.current===task.id)setRecording({item,version:task.version,revision:draft.number});
                      } catch(reason){fail(reason);}
                    }}>导入真人录制成片</button>}
                    <button
                      className="secondary"
                      disabled={busy}
                      onClick={() => {
                        setEditing({
                          version: task.version,
                          title: draft.title,
                          body: draft.body,
                          notes: draft.notes,
                          source_refs: [...draft.source_refs],
                        });
                        setConflict(false);
                        setError("");
                      }}
                    >
                      编辑稿件
                    </button>
                    <button
                      className="secondary"
                      onClick={() =>
                        void copy(`${draft.title}\n\n${draft.body}`)
                      }
                    >
                      复制稿件
                    </button>
                    <button
                      className="primary"
                      disabled={busy || task.status === "approved"}
                      onClick={() =>
                        void mutate(
                          "/approve",
                          "POST",
                          { expected_version: task.version },
                          "当前稿件已确认，尚未发布。继续修改会生成新的待确认版本。",
                        )
                      }
                    >
                      {task.status === "approved"
                        ? "当前版本已确认"
                        : "确认当前稿件"}
                    </button>
                  </div>
                </section>
              )}
              {editor && (
                <section className="panel ip-editor creation-editor">
                  <h2>修改稿件</h2>
                  <p className="muted">
                    保存产生新版本，需要重新确认。编辑期间暂停自动刷新。
                  </p>
                  <p role="status" className={editorDraftStatus.state === "error" || editorDraftStatus.state === "conflict" ? "alert error" : "footnote"}>
                    {editorDraftStatus.state === "empty" ? "编辑会自动暂存在本机，尚未提交为稿件版本。" : editorDraftStatus.message}
                  </p>
                  {conflict && (
                    <p className="alert error" role="status">
                      稿件版本已变化，你输入的内容保留在下方。请先复制文字，再取消编辑并读取最新稿件后合并。
                    </p>
                  )}
                  <form onSubmit={save}>
                    <fieldset className="ip-fieldset" disabled={busy}>
                      <label htmlFor="creation-title">稿件标题 *</label>
                      <input
                        id="creation-title"
                        value={editor.title}
                        required
                        onChange={(e) =>
                          setEditing({ ...editor, title: e.target.value })
                        }
                      />
                      <label htmlFor="creation-body">稿件正文 *</label>
                      <ScriptEditor
                        id="creation-body"
                        label="稿件正文"
                        rows={18}
                        value={editor.body}
                        required
                        onChange={(body) =>
                          setEditing({ ...editor, body })
                        }
                      />
                      <label htmlFor="creation-notes">来源、假设与说明</label>
                      <textarea
                        id="creation-notes"
                        rows={3}
                        value={editor.notes}
                        onChange={(e) =>
                          setEditing({ ...editor, notes: e.target.value })
                        }
                      />
                      <div className="ip-actions">
                        <button
                          className="primary"
                          disabled={
                            conflict || editorDraftStatus.state === "conflict" ||
                            !editor.title.trim() ||
                            !editor.body.trim()
                          }
                        >
                          保存稿件新版本
                        </button>
                        <button
                          type="button"
                          className="secondary"
                          onClick={() =>
                            void copy(
                              `${editor.title}\n\n${editor.body}\n\n${editor.notes}`,
                            )
                          }
                        >
                          复制当前编辑
                        </button>
                        <button
                          type="button"
                          className="secondary"
                          onClick={async () => {
                            if (
                              await confirm({
                                title: "放弃未保存的修改？",
                                message: "将关闭稿件编辑并读取最新版本，尚未保存的修改会丢失。",
                                confirmLabel: "放弃修改",
                                cancelLabel: "继续编辑",
                                tone: "danger",
                              })
                            ) {
                              if (!clearEditorDraft()) return;
                              setConflict(false);
                              setError("");
                            }
                          }}
                        >
                          取消稿件编辑
                        </button>
                      </div>
                    </fieldset>
                  </form>
                </section>
              )}
              {!!task.revisions.length && (
                <section className="panel creation-detail">
                  <h2>稿件历史</h2>
                  <p className="footnote">
                    最近 20 个版本，只读查看；已确认不表示已发布。
                  </p>
                  <div className="creation-revisions">
                    {task.revisions.map((value) => (
                      <button
                        className="secondary"
                        key={value.number}
                        onClick={() => void loadHistory(value.number)}
                      >
                        查看版本 {value.number}
                        {task.approved_revision === value.number
                          ? " · 已确认"
                          : ""}
                      </button>
                    ))}
                  </div>
                  {history && (
                    <article
                      className="creation-history"
                      data-revision-number={history.number}
                    >
                      <h3>
                        历史版本 {history.number} · {history.title}
                      </h3>
                      <pre className="creation-body">{history.body}</pre>
                      <p className="ip-summary">{history.notes}</p>
                      <p className="footnote">
                        此版本保存时 IP{" "}
                        {history.context_snapshot.versions.profile} · 计划{" "}
                        {history.context_snapshot.versions.plan} ·{" "}
                        {history.materials_snapshot.length} 份材料
                      </p>
                      <button
                        className="secondary"
                        onClick={() =>
                          void copy(`${history.title}\n\n${history.body}`)
                        }
                      >
                        复制历史稿件
                      </button>
                    </article>
                  )}
                </section>
              )}
            </>
          )}
        </div>
      </div>
      <textarea
        className="ip-prompt creation-copy-fallback"
        aria-label="手动复制稿件"
        ref={copyRef}
        hidden
        readOnly
        rows={8}
      />
    </div>
  );
}
