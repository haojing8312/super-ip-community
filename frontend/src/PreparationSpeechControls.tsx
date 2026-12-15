import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { preparationApi, type PreparationSpeechJob, type PreparationWorkspace } from "./publish-preparation-api";
import { ApiError } from "./api";

const ongoing = (job: PreparationSpeechJob | null) => !!job && ["queued", "running"].includes(job.status);
const duration = (seconds: number) => `${Math.floor(Math.max(0, seconds) / 60)}:${String(Math.floor(Math.max(0, seconds) % 60)).padStart(2, "0")}`;

export default function PreparationSpeechControls(props: { workspace: PreparationWorkspace; active: boolean; disabled: boolean; text: string; onRecognized: (text: string, expectedVersion: number) => Promise<boolean>; onAuthError: (error: unknown) => void }) {
  const [job, setJob] = useState<PreparationSpeechJob | null>(null);
  const [busy, setBusy] = useState(false); const [error, setError] = useScopedError(); const [clock, setClock] = useState(Date.now());
  const [saveFailed, setSaveFailed] = useState(false);
  const callbacks = useRef(props); callbacks.current = props;
  const attempted = useRef(""); const request = useRef(""); const alive = useRef(true);
  const fail = (error: unknown) => { if (error instanceof ApiError && isAuthenticationError(error)) callbacks.current.onAuthError(error); setError(error instanceof Error ? error : "识别未完成，请重试"); };
  useEffect(() => {
    alive.current = props.active;
    if (!props.active) return;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() { try { const result = await preparationApi.speech(props.workspace.id); if (alive.current) setJob(result.job); } catch (error) { if (alive.current) fail(error); } if (alive.current) timer = setTimeout(() => void poll(), 1800); }
    void poll(); return () => { alive.current = false; clearTimeout(timer); };
  }, [props.workspace.id, props.active]);
  useEffect(() => { if (!ongoing(job)) return; const timer = setInterval(() => setClock(Date.now()), 1000); return () => clearInterval(timer); }, [job?.id, job?.status]);
  useEffect(() => {
    if (!props.active || job?.stale || job?.status !== "succeeded" || !job.result?.text || attempted.current === job.id || props.disabled) return;
    attempted.current = job.id;
    void callbacks.current.onRecognized(job.result.text, job.expected_version).then(saved => { if (alive.current) setSaveFailed(!saved); }).catch(fail);
  }, [job?.id, job?.status, job?.stale, props.active, props.disabled]);
  async function start() {
    if (busy || ongoing(job)) return;
    setBusy(true); setError(""); request.current ||= crypto.randomUUID();
    try { const result = await preparationApi.recognize(props.workspace.id, props.workspace.version, request.current); if (alive.current) setJob(result.job); request.current = ""; }
    catch (error) { fail(error); if (error instanceof ApiError && error.status > 0 && error.status < 500) request.current = ""; }
    finally { if (alive.current) setBusy(false); }
  }
  const canCopy = job?.result?.text || job?.partial_result?.text;
  return <div className="preparation-speech">
    <div className="pd-inline-actions"><button type="button" className="pd-secondary" disabled={props.disabled || busy || ongoing(job) || !!job?.stale} onClick={() => void start()}>{busy ? "正在准备识别…" : ongoing(job) ? "正在识别视频内容" : "识别视频内容"}</button>
      {ongoing(job) && <button type="button" className="pd-secondary" disabled={busy} onClick={() => { if (job) void preparationApi.stopSpeech(props.workspace.id, job.id).then(value => { if (alive.current) setJob(value.job); }).catch(fail); }}>停止识别</button>}
      {canCopy && canCopy !== props.text && <button type="button" className="pd-secondary" onClick={() => void navigator.clipboard.writeText(canCopy).catch(() => setError("复制失败，请重新打开工作台后重试"))}>复制已识别内容</button>}
      {saveFailed && !job?.stale && job?.status === "succeeded" && job.result?.text && !props.text.trim() && !props.workspace.source_text.trim() && !props.disabled && <button type="button" className="pd-secondary" onClick={() => { if (job.result) void callbacks.current.onRecognized(job.result.text, job.expected_version).then(saved => { if (alive.current) setSaveFailed(!saved); }).catch(fail); }}>重新保存识别内容</button>}
    </div>
    {job && <p role="status" className="pd-muted">{job.stage}{ongoing(job) && ` · ${job.started_at ? "已用" : "已等待"} ${duration((clock - Date.parse(job.started_at || job.created_at)) / 1000)}`}{!!job.progress?.recognized_seconds && ` · 已识别 ${duration(job.progress.recognized_seconds)}${job.progress.duration ? ` / ${duration(job.progress.duration)}` : ""}`}</p>}
    {(error || job?.error) && <p role="alert" className="pd-error-text">{error || job?.error?.message}</p>}
    {job?.business_number && <details><summary>识别任务编号</summary><button type="button" className="pd-text-button" onClick={() => void navigator.clipboard.writeText(job.business_number!).catch(() => setError("复制失败，请手动选中编号复制"))}>{job.business_number}</button></details>}
  </div>;
}
