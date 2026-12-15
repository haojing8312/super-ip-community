import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { useLocalDraft } from "./localDraft";
import { preparationApi, preparationFile, preparationJobsApi, preparationTitleCoverApi, type PreparationSource, type PreparationWorkspace } from "./publish-preparation-api";
import { productionApi, productionFile, type ProductionContext, type ProductionState, type PublishInput } from "./production-api";
import TitleCoverWorkspace, { type TitleCoverDraftSnapshot } from "./production/TitleCoverWorkspace";
import PublishStudio from "./PublishStudio";
import ScriptEditor from "./generation/ScriptEditor";
import PreparationSpeechControls from "./PreparationSpeechControls";
import { channelNames, titleCoverApi } from "./title-cover-api";
import { FileDownloadLink } from "./LocalFileActions";
import "./production-studio.css";
import "./publish-preparation.css";

type Props = PreparationSource & { workspaceId?: string; userId: string; active?: boolean; onBack: () => void; onAuthError: (error: unknown) => void; onOpenSettings: () => void };
export default function PublishPreparationWorkspace(props: Props) {
  return <SourceWorkspace key={`${props.userId}:${props.source_kind}:${props.source_id}:${props.workspaceId || ""}`} {...props} />;
}
function SourceWorkspace(props: Props) {
  const [workspace, setWorkspace] = useState<PreparationWorkspace | null>(null);
  const [error, setError] = useScopedError();
  const alive = useRef(true);
  const current = useRef(props); current.current = props;
  const open = useCallback(async () => {
    try { const value = await (props.workspaceId ? preparationApi.workspace(props.workspaceId) : preparationApi.open({ source_kind: props.source_kind, source_id: props.source_id })); if (alive.current) { setWorkspace(value.workspace); setError(""); } }
    catch (error) { if (alive.current) { setError(error instanceof Error ? error : "视频资料读取失败，请重试。"); if (error instanceof ApiError && isAuthenticationError(error)) current.current.onAuthError(error); } }
  }, [props.source_kind, props.source_id, props.workspaceId]);
  useEffect(() => { alive.current = props.active !== false; if (alive.current) void open(); return () => { alive.current = false; }; }, [open, props.active]);
  if (!workspace) return <section className="pd-panel"><button type="button" className="pd-secondary" onClick={props.onBack}>返回</button><p role={error ? "alert" : "status"}>{error || "正在读取最终视频…"}</p>{error && <button type="button" onClick={() => void open()}>重新读取</button>}</section>;
  return <BoundWorkspace key={workspace.id} {...props} workspace={workspace} onWorkspace={setWorkspace} />;
}
function BoundWorkspace({ workspace, onWorkspace, ...props }: Props & { workspace: PreparationWorkspace; onWorkspace: (value: PreparationWorkspace) => void }) {
  const [context, setContext] = useState<ProductionContext | null>(null);
  const [state, setState] = useState<ProductionState>({ artifact: { label: "标题封面", state: "empty" }, statusText: "正在读取", busy: false, canNext: false });
  const [input, setInput] = useState<(PublishInput & { source_key: string }) | null>(null);
  const navigation = useLocalDraft<{ stage: "cover" | "publish" | "history"; batch?: string }>({ userId: props.userId, kind: `publishing-stage:${workspace.id}`,
    initialValue: () => ({ stage: "cover" }), validate: (value: unknown): value is { stage: "cover" | "publish" | "history"; batch?: string } => !!value && typeof value === "object" && ["cover", "publish", "history"].includes((value as { stage: string }).stage) && ((value as { batch?: unknown }).batch === undefined || typeof (value as { batch?: unknown }).batch === "string") });
  const batch = navigation.value.stage === "history" ? navigation.value.batch || "" : "";
  const setBatch = (id: string) => navigation.update({ stage: id ? "history" : "publish", batch: id || undefined });
  const returnToCover = () => { if (navigation.update({ stage: "cover" })) setInput(null); };
  const [error, setError] = useScopedError();
  const [saving, setSaving] = useState(false);
  const titleCoverDraft = useRef<(() => TitleCoverDraftSnapshot) | null>(null);
  const [restoredTitleCover, setRestoredTitleCover] = useState<TitleCoverDraftSnapshot>();
  const rememberTitleCover = useCallback((capture: (() => TitleCoverDraftSnapshot) | null) => { titleCoverDraft.current = capture; }, []);
  const alive = useRef(true);
  const callbacks = useRef(props); callbacks.current = props;
  const workflow = !!workspace.production_project_id;
  const draft = useLocalDraft<{ body: string; base: number }>({ userId: props.userId, kind: `publishing-source:${workspace.id}`,
    initialValue: () => ({ body: workspace.source_text, base: workspace.version }), validate: (value: unknown): value is { body: string; base: number } => !!value && typeof value === "object" && typeof (value as { body: unknown }).body === "string" && Number.isInteger((value as { base: unknown }).base) });
  const dirty = !workflow && draft.value.body !== workspace.source_text;
  const sourceRef = useRef({ workspace, draft: draft.value }); sourceRef.current = { workspace, draft: draft.value };
  const blocked = saving || ["conflict", "error"].includes(draft.status.state) || ["conflict", "error"].includes(navigation.status.state) || dirty;
  function retainTitleCover(next: PreparationWorkspace, snapshot?: TitleCoverDraftSnapshot) {
    const current = sourceRef.current.workspace;
    if (snapshot?.user_id === callbacks.current.userId && snapshot.project_id === current.id && snapshot.revision === current.content_version && snapshot.source_job_id === current.media_job_id
      && next.id === current.id && next.media_job_id === current.media_job_id && next.content_version !== current.content_version)
      setRestoredTitleCover({ ...snapshot, revision: next.content_version });
  }
  const refresh = useCallback(async () => {
    try { const value = await (workflow ? productionApi.context(workspace.id) : preparationApi.context(workspace.id)); if (alive.current) { setContext(value); setError(""); } }
    catch (error) { if (alive.current) { setError(error instanceof Error ? error : "读取失败，请重试。"); if (error instanceof ApiError && isAuthenticationError(error)) callbacks.current.onAuthError(error); } }
  }, [workspace.id, workflow]);
  useEffect(() => {
    alive.current = props.active !== false;
    if (props.active === false) return;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() { await refresh(); if (alive.current) timer = setTimeout(() => void poll(), 2500); }
    void poll(); return () => { alive.current = false; clearTimeout(timer); };
  }, [refresh, props.active]);
  async function saveText() {
    if (saving || !draft.value.body.trim() || state.busy) return;
    const currentTitleCover = titleCoverDraft.current?.();
    setSaving(true); setError("");
    try { const value = await preparationApi.text(workspace.id, draft.value.body, draft.value.base); if (!alive.current) return; retainTitleCover(value.workspace, currentTitleCover); onWorkspace(value.workspace); draft.update({ body: value.workspace.source_text, base: value.workspace.version }); await refresh(); }
    catch (error) { if (alive.current) setError(error instanceof Error ? error : "正文保存失败，当前输入已保留。"); }
    finally { if (alive.current) setSaving(false); }
  }
  async function saveRecognized(text: string, expectedVersion: number) {
    const current = sourceRef.current;
    if (workflow || current.workspace.version !== expectedVersion || current.workspace.source_text.trim() || current.draft.body.trim() || ["conflict", "error"].includes(draft.status.state)) return false;
    const currentTitleCover = titleCoverDraft.current?.();
    setSaving(true); setError("");
    try {
      let value;
      try { value = await preparationApi.text(workspace.id, text, expectedVersion); }
      catch (error) { const latest = await preparationApi.workspace(workspace.id); if (latest.workspace.source_text !== text) throw error; value = latest; }
      if (!alive.current) return false;
      retainTitleCover(value.workspace, currentTitleCover);
      onWorkspace(value.workspace);
      draft.update(previous => ({ body: previous.body.trim() ? previous.body : value.workspace.source_text, base: value.workspace.version }));
      await refresh(); return true;
    } catch (error) { if (alive.current) setError(error instanceof Error ? error : "识别内容暂未保存，当前输入仍保留"); return false; }
    finally { if (alive.current) setSaving(false); }
  }
  async function continueToPublish() {
    try { const value = workflow ? { ...await productionApi.publishInput(workspace.id), source_key: `workflow:${workspace.id}:${context?.creation?.revision}:${context?.workspace.version}` } : await preparationApi.publish(workspace.id); if (alive.current && navigation.update({ stage: "publish" })) { setInput(value); setError(""); } }
    catch (error) { if (alive.current) { setError(error instanceof Error ? error : "发布资料暂不可用，请重试。"); if (error instanceof ApiError && isAuthenticationError(error)) callbacks.current.onAuthError(error); } }
  }
  useEffect(() => { if (props.active !== false && navigation.value.stage === "publish" && !input && context) void continueToPublish(); }, [props.active, navigation.value.stage, !!context]);
  const active = props.active !== false;
  return <div className="reference-clone"><div className="pd-studio">
    <header className="pd-panel-heading">{navigation.value.stage !== "cover" && <h2>发布准备</h2>}<button type="button" className="pd-secondary" disabled={saving || state.busy} onClick={() => navigation.value.stage !== "cover" ? returnToCover() : props.onBack()}>{navigation.value.stage !== "cover" ? "返回最终视频" : props.source_kind === "content" ? "返回内容中心" : "返回成片"}</button></header>
    {["conflict", "error"].includes(navigation.status.state) && <p role="alert" className="pd-alert error">{navigation.status.message}<button type="button" onClick={navigation.reload}>重新读取保存位置</button></p>}
    {error && <div className="pd-alert error" role="alert">{error}<button type="button" className="pd-text-button" onClick={() => void refresh()}>重新读取</button></div>}
    {batch ? <PublishStudio active={active} userId={props.userId} mode="history" initialBatchId={batch} onBack={() => setBatch("")} onSubmitted={setBatch} onAuthError={props.onAuthError} onSettings={props.onOpenSettings} /> : input ? <PublishStudio active={active} userId={props.userId} mode="prepare" job={input.media_job}
      initialMetadata={{ title: input.title, body: input.body, tags: input.tags, channels: input.channels, channelCovers: input.channel_covers, channelCoverVariants: input.channel_cover_variants, channelMetadata: input.channel_metadata, sourceKey: input.source_key, copySource: input.copy_source }}
      onBack={returnToCover} onSubmitted={setBatch} onAuthError={props.onAuthError} onSettings={props.onOpenSettings} /> : navigation.value.stage === "publish" ? <p role="status">正在恢复发布资料…{error && <button type="button" className="pd-secondary" onClick={() => void continueToPublish()}>重新读取发布资料</button>}</p> : <>
      <details open={!workspace.source_text || dirty}><summary>视频内容</summary><ScriptEditor label="视频正文" rows={5} value={workflow ? context?.creation?.body || workspace.source_text : draft.value.body} onChange={body => draft.update(previous => ({ ...previous, body }))} readOnly={workflow} disabled={saving || state.busy || state.artifact.state === "running"} />
        {!workflow && <PreparationSpeechControls key={`${workspace.id}:${workspace.media_job_id}`} workspace={workspace} active={active} disabled={saving || state.busy || ["conflict", "error"].includes(draft.status.state)} text={draft.value.body} onRecognized={saveRecognized} onAuthError={props.onAuthError} />}
        {dirty && <button type="button" className="pd-secondary" disabled={saving || !draft.value.body.trim()} onClick={() => void saveText()}>{saving ? "正在保存…" : "保存视频内容"}</button>}
        {!workspace.source_text && <p className="pd-muted">可识别视频语音，也可直接填写内容说明，再生成标题与简介。</p>}
        {["conflict", "error"].includes(draft.status.state) && <p role="alert">{draft.status.message}</p>}
      </details>
      {context && <TitleCoverWorkspace key={`${workspace.id}:${workspace.content_version}`} context={context} userId={props.userId} active={active} blocked={blocked} restoredDraft={restoredTitleCover} onDraftReady={rememberTitleCover} workspaceApi={workflow ? titleCoverApi : preparationTitleCoverApi} jobsApi={workflow ? productionApi : preparationJobsApi} jobFile={workflow ? productionFile : preparationFile}
        onState={setState} onChanged={() => {}} onRefresh={refresh} onContinue={() => void continueToPublish()} onAuthError={props.onAuthError} onOpenSettings={props.onOpenSettings} />}
      {!!workspace.legacy_materials?.length && <details><summary>此前保存的发布资料</summary>{workspace.legacy_materials.map(item => <article key={item.id}><h3>{channelNames[item.platform] || item.platform} · {item.title}</h3><p>{item.description}</p>{item.file_url && <><img src={item.file_url} alt={`${item.title}历史封面`} className="preparation-legacy-cover" /><FileDownloadLink fileUrl={item.file_url}>下载历史封面</FileDownloadLink></>}</article>)}</details>}
      <footer className="pd-inline-actions"><span className="pd-muted" role="status">{dirty ? "请先保存视频内容" : state.busy || ["running", "failed"].includes(state.artifact.state) ? state.statusText : ""}</span><button type="button" className="pd-primary" disabled={!state.canNext || blocked || !!error} onClick={() => state.next?.()}>{state.nextLabel || "下一步"}</button></footer>
    </>}
  </div></div>;
}
