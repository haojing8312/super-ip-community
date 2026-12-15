import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { ApiError } from "./api";
import { isAuthenticationError } from "./feedback-policy";
import { FileDownloadLink } from "./LocalFileActions";
import MediaPreview from "./MediaPreview";
import { pauseOtherVideoPreviews } from "./media-playback";
import type { ProductionState } from "./production-api";
import { pictureAspect } from "./template-browser-model";
import AiEditEffects from "./ai-edit/AiEditEffects";
import { aiEditApi, importVideo, outputFile, sourceFile } from "./ai-edit/api";
import { formatTime } from "./ai-edit/time";
import type { AiEditProject } from "./ai-edit/types";
import "./AiEditStudio.css";
import { MotionGitGuide } from "./MotionGitGuide";

export interface AiEditStudioProps {
  materialIntent?: { token: string; items: import("./material-library-api").MaterialRef[] } | null;
  onMaterialsHandled?: (token: string) => void;
  userId: string;
  active: boolean;
  initialProjectId?: string | null;
  openProjectIntent?: { token: string; projectId: string } | null;
  onAuthError: (error: unknown) => void;
  onState?: (state: ProductionState) => void;
  onOpenPublish?: (project: AiEditProject) => void;
  importIntent?: { token: string; mediaJobId: string } | null;
  onImportHandled?: (token: string, projectId?: string) => void;
  onWorkDirectory?: () => void;
  onComponents?: () => void;
}

type Source = { kind: "file"; key: string; file: File } | { kind: "history" | "work"; key: string; id: string };
const errorText = (error: unknown) => error instanceof Error ? error.message : "读取视频失败，请重试。";
const titleOf = (project: AiEditProject) => project.source_title || project.original_filename || "已导入视频";

export default function AiEditStudio(props: AiEditStudioProps) {
  return <VideoLibrary key={props.userId} {...props} />;
}

function VideoLibrary(props: AiEditStudioProps) {
  const [source, setSource] = useState<Source | null>(() => props.initialProjectId
    ? { kind: "history", id: props.initialProjectId, key: crypto.randomUUID() } : null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [items, setItems] = useState<AiEditProject[]>([]);
  const [historyError, setHistoryError] = useState("");
  const [validation, setValidation] = useState("");
  const picker = useRef<HTMLInputElement>(null);
  const seen = useRef({ work: "", history: "" });
  const callbacks = useRef(props);
  callbacks.current = props;

  useEffect(() => {
    if (!props.active) return;
    const work = props.importIntent, history = props.openProjectIntent;
    if (work && seen.current.work !== work.token) {
      seen.current.work = work.token;
      setSource({ kind: "work", key: work.token, id: work.mediaJobId });
    } else if (history && seen.current.history !== history.token) {
      seen.current.history = history.token;
      setSource({ kind: "history", key: history.token, id: history.projectId });
    } else return;
    setHistoryOpen(false);
    setValidation("");
  }, [props.active, props.importIntent, props.openProjectIntent]);

  useEffect(() => {
    if (!props.active || !historyOpen) return;
    let watching = true;
    setHistoryError("");
    aiEditApi.projects().then(result => { if (watching) setItems(result.items); }).catch(error => {
      if (!watching) return;
      setHistoryError(errorText(error));
      if (isAuthenticationError(error)) callbacks.current.onAuthError(error);
    });
    return () => { watching = false; };
  }, [historyOpen, props.active]);

  useEffect(() => {
    if (!source) callbacks.current.onState?.({ artifact: { label: "当前剪辑成片", state: "empty", summary: "" },
      statusText: "等待导入视频", busy: false, canNext: false, unlockedSteps: [5] });
  }, [source]);

  const [motionDrop, setMotionDrop] = useState<File>();
  function choose(file?: File) {
    if (!file) return;
    if (!source && /\.(motion|zip)$/i.test(file.name)) {
      setValidation("");
      setMotionDrop(file);
      return;
    }
    if (!/\.(mp4|mov|webm)$/i.test(file.name) || !file.size || file.size > 500 * 1024 * 1024) {
      setValidation("请选择不超过 500 MB 的 MP4、MOV 或 WebM 视频。"); return;
    }
    setValidation("");
    setMotionDrop(undefined);
    setHistoryOpen(false);
    setSource({ kind: "file", key: crypto.randomUUID(), file });
  }
  function drop(event: DragEvent) {
    event.preventDefault();
    if (event.dataTransfer.files.length === 1) choose(event.dataTransfer.files[0]);
    else setValidation("每次可导入一个视频。");
  }
  return <section className="ai-edit-simple" data-testid="ai-edit-studio" onPlayCapture={pauseOtherVideoPreviews}>
    <header className="aes-heading"><h2>AI 剪辑</h2>
      <div className="mg-top-actions">
      {!source && <MotionGitGuide active={props.active} dropped={motionDrop} />}
      <button type="button" className="pd-secondary" aria-expanded={historyOpen} onClick={() => setHistoryOpen(!historyOpen)}>历史剪辑</button>
      </div>
    </header>
    {historyOpen && <section className="aes-history" aria-label="历史剪辑">
      {historyError ? <p role="alert">{historyError}</p> : items.length ? items.map(item =>
        <button type="button" className="pd-secondary" key={item.id} onClick={() => {
          setHistoryOpen(false); setValidation(""); setSource({ kind: "history", key: crypto.randomUUID(), id: item.id });
        }}>{titleOf(item)} · {formatTime(item.duration)}</button>) : <p>暂无历史剪辑</p>}
    </section>}
    <input hidden type="file" ref={picker} accept=".mp4,.mov,.webm" aria-label="选择要剪辑的视频"
      onChange={e => { choose(e.target.files?.[0]); e.target.value = ""; }} />
    {validation && <p role="alert">{validation}</p>}
    {source ? <VideoWorkspace key={source.key} source={source} owner={props} choose={() => picker.current?.click()} />
      : <div className="aes-empty" onDragOver={e => e.preventDefault()} onDrop={drop}>
        <h3>选择要剪辑的视频</h3><p>拖入 MP4、MOV 或 WebM 视频，最大 500 MB。</p>
        <button className="pd-primary" type="button" onClick={() => picker.current?.click()}>导入视频</button>
      </div>}
  </section>;
}

function VideoWorkspace({ source, owner, choose }: { source: Source; owner: AiEditStudioProps; choose: () => void }) {
  const [project, setProject] = useState<AiEditProject | null>(null);
  const [error, setError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [blobUrl, setBlobUrl] = useState("");
  const [showOutput, setShowOutput] = useState(false);
  const [aspect, setAspect] = useState<"landscape" | "portrait">();
  const [previewFailed, setPreviewFailed] = useState(false);
  const [upload] = useState(() => ({ requestId: crypto.randomUUID(), sourceId: "" }));
  const sequence = useRef(0);
  const latest = useRef(owner);
  latest.current = owner;
  const player = useRef<HTMLVideoElement>(null);
  const selectedFile = source.kind === "file" && !project ? source.file : null;

  useEffect(() => {
    if (!selectedFile) { setBlobUrl(""); return; }
    const url = URL.createObjectURL(selectedFile);
    setBlobUrl(url);
    return () => URL.revokeObjectURL(url);
  }, [selectedFile]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setError("");
    async function load() {
      if (signal.aborted) return;
      let result;
      if (source.kind === "file") {
        if (!upload.sourceId) upload.sourceId = (await importVideo(source.file, upload.requestId, signal)).sourceId;
        if (signal.aborted) return;
        result = await aiEditApi.create(upload.sourceId, source.key);
      } else if (source.kind === "work") {
        result = await aiEditApi.fromMedia(source.id, source.key);
      } else {
        result = await aiEditApi.project(source.id);
        if (result.project.id !== source.id) throw new Error("视频记录不匹配，请重新打开。");
      }
      if (signal.aborted) return;
      setProject(result.project);
      if (source.kind === "work") latest.current.onImportHandled?.(source.key, result.project.id);
    }
    // Allow the StrictMode setup/cleanup pair to settle before issuing an import.
    void Promise.resolve().then(load).catch(failure => {
      if (signal.aborted) return;
      if (failure instanceof ApiError && failure.code === "upload_restart_required") upload.requestId = crypto.randomUUID();
      setError(errorText(failure));
      if (isAuthenticationError(failure)) latest.current.onAuthError(failure);
    });
    return () => { controller.abort(); ++sequence.current; };
  }, [source, attempt, upload]);

  const projectId = project?.id;
  const refresh = useCallback(async () => {
    if (!projectId) return;
    const ticket = ++sequence.current;
    try {
      const result = await aiEditApi.project(projectId);
      if (ticket === sequence.current && result.project.id === projectId) { setProject(result.project); setError(""); }
    } catch (failure) {
      if (ticket !== sequence.current) return;
      setError(errorText(failure));
      if (isAuthenticationError(failure)) latest.current.onAuthError(failure);
    }
  }, [projectId]);

  useEffect(() => {
    if (!owner.active) { player.current?.pause(); return; }
    if (!projectId) return;
    const timer = window.setInterval(() => void refresh(), 4500);
    return () => window.clearInterval(timer);
  }, [owner.active, projectId, refresh]);

  const hasOutput = Boolean(project?.media_job_id && project.output_file_url);
  const showingResult = hasOutput && showOutput;
  const preview = project ? showingResult ? outputFile(project) : sourceFile(project) : blobUrl;
  const title = project ? titleOf(project) : selectedFile?.name || "读取视频";
  const loading = !project && !error;
  useEffect(() => { setPreviewFailed(false); }, [preview]);
  useEffect(() => {
    latest.current.onState?.({ artifact: { label: "当前剪辑成片", state: error ? "failed" : loading ? "running" : hasOutput ? "ready" : "editing", summary: title },
      statusText: error || (loading ? "正在读取视频" : hasOutput ? "可保存成片" : "请选择剪辑模板"),
      busy: loading, canNext: hasOutput && !loading, unlockedSteps: hasOutput ? [6, 7] : [5] });
  }, [loading, hasOutput, title, error]);
  return <>
    <div className="aes-status" role="status">{error || (loading ? "正在准备视频…" : "")}
      {error && <button type="button" className="pd-text-button" onClick={() => project ? void refresh() : setAttempt(value => value + 1)}>重试</button>}
    </div>
    <div className="aes-workspace"><aside className="aes-source">
      <header className="aes-heading"><strong>{showingResult ? "剪辑成片" : "原视频"}</strong><button type="button" className="pd-text-button" onClick={choose}>更换视频</button></header>
      {preview && <MediaPreview key={preview} ref={player} src={preview} controls preload="metadata" onError={() => setPreviewFailed(true)}
        onLoadedMetadata={e => { if (!showingResult) setAspect(pictureAspect(e.currentTarget.videoWidth, e.currentTarget.videoHeight)); }} />}
      {previewFailed && <p role="status">此视频暂时无法预览。</p>}
      <p className="aes-filename">{title}</p>
      {project && <small>{formatTime(project.duration)}</small>}
      {project && hasOutput && <div className="aes-actions">
        <button className="pd-secondary" onClick={() => setShowOutput(!showOutput)}>{showingResult ? "查看原片" : "查看成片"}</button>
        <FileDownloadLink className="pd-primary" fileUrl={outputFile(project)}>保存成片</FileDownloadLink>
        {owner.onOpenPublish && <button className="pd-secondary" onClick={() => owner.onOpenPublish?.(project)}>准备发布素材</button>}
      </div>}
    </aside><div className="aes-editing">{project ? <AiEditEffects project={project} userId={owner.userId} active={owner.active} blocked={Boolean(error)}
      sourceAspect={aspect} materialIntent={owner.materialIntent} onMaterialsHandled={owner.onMaterialsHandled} onAuthError={owner.onAuthError}
      onRefresh={refresh} onSelected={next => { if (next.id === project.id) { ++sequence.current; setProject(next); setShowOutput(true); } }} />
      : <div className="aes-wait">视频准备完成后可选择模板。</div>}</div></div>
  </>;
}
