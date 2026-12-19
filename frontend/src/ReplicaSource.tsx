import { useEffect, useRef, useState } from "react";
import { useTaskSpeechFees } from './task-speech-fees';
import { api, ApiError, type VideoDownloadJob, type VideoSource, type VideoTranscriptionJob } from "./api";
import { useLocalDraft } from "./localDraft";

type Saved = { input: string; requestId: string; downloadId: string; sourceId: string; asrId: string; asrRequestId: string; boundReference: string };
const empty = (): Saved => ({ input: "", requestId: "", downloadId: "", sourceId: "", asrId: "", asrRequestId: "", boundReference: "" });
export default function ReplicaSource({ userId, scenario, active, disabled, jobId, referenceId, onPrepareJob, onBusy, onAsset, onTranscript, onError, allowTranscript = true }: {
  userId: string; scenario: string; active: boolean; disabled: boolean; jobId: string; referenceId: string;
  onPrepareJob: () => Promise<string>; onBusy: (busy: boolean) => void;
  allowTranscript?: boolean;
  onAsset: (id: string, name: string) => void; onTranscript: (text: string) => void; onError: (e: unknown) => void;
}) {
  const confirmTaskFee = useTaskSpeechFees(active);
  const draft = useLocalDraft<Saved>({ userId, kind: `replica-source:${scenario}`, initialValue: empty,
    validate: (v): v is Saved => !!v && ["input", "requestId", "downloadId", "sourceId", "asrId", "asrRequestId", "boundReference"].every(k => typeof (v as Record<string, unknown>)[k] === "string") });
  const [source, setSource] = useState<VideoSource | null>(null), [job, setJob] = useState<VideoDownloadJob | null>(null);
  const [busy, setBusy] = useState(false), [message, setMessage] = useState("");
  const alive = useRef(true), callback = useRef({ onAsset, onTranscript, onBusy, onError, referenceId }); callback.current = { onAsset, onTranscript, onBusy, onError, referenceId };
  const savedRef = useRef(draft.value); savedRef.current = draft.value;
  useEffect(() => { alive.current = true; return () => { alive.current = false; callback.current.onBusy(false); }; }, []);
  const importing = Boolean(draft.value.downloadId);
  useEffect(()=>{if(scenario === "viral") callback.current.onBusy(busy || importing)},[busy,importing,scenario]);
  const storageBlocked = ["conflict", "error"].includes(draft.status.state);
  function working(value: boolean) { setBusy(value); callback.current.onBusy(value); }
  async function refreshSource(sourceId: string, valid:()=>boolean) {
    setMessage("");
    const result = await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(sourceId)}`);
    const matches = () => alive.current && valid() && result.source.id===sourceId
      && savedRef.current.sourceId===sourceId && savedRef.current.boundReference===callback.current.referenceId
      && result.source.asset_id===callback.current.referenceId;
    if(!matches())return;
    setSource(result.source);
    if (result.source.transcription_job_id && ['failed', 'interrupted'].includes(result.source.transcription_status)) {
      const detail = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(sourceId)}/transcriptions/${encodeURIComponent(result.source.transcription_job_id)}`);
      if (matches()) setMessage(detail.job.error?.message || '提取视频原文未完成，请在这里重试。');
    }
    if (result.source.transcript && matches()) callback.current.onTranscript(result.source.transcript);
    return result.source;
  }
  useEffect(() => {
    if (!active || !draft.value.downloadId) return;
    let cancelled = false;
    async function poll() { try {
      const result = await api<{ job: VideoDownloadJob }>(`/media/video-downloads/${encodeURIComponent(draft.value.downloadId)}`);
      if (cancelled) return; setJob(result.job);
      if (result.job.video_source_id && result.job.status === "succeeded") {
        const {source} = await api<{source:VideoSource}>(`/media/video-sources/${encodeURIComponent(result.job.video_source_id)}`);
        if (!source?.asset_id || source.id !== result.job.video_source_id || cancelled || !alive.current || savedRef.current.downloadId!==draft.value.downloadId) return;
        draft.update(previous => ({ ...previous, downloadId: "", sourceId: source.id, boundReference: source.asset_id!, asrId: "", asrRequestId: "" }));
        callback.current.onAsset(source.asset_id, source.original_filename || "参考视频");
      } else if (["failed", "cancelled", "interrupted"].includes(result.job.status)) draft.update(p => ({ ...p, downloadId: "" }));
    } catch (e) { if (!cancelled) callback.current.onError(e); } }
    void poll(); const timer = window.setInterval(poll, 3500); return () => { cancelled = true; clearInterval(timer); };
  }, [active, draft.value.downloadId]);
  useEffect(() => {
    if (!active || !draft.value.sourceId || draft.value.boundReference !== referenceId) return;
    let cancelled = false; let timer: number | undefined;
    async function poll() { try {
      if (cancelled) return; const value = await refreshSource(draft.value.sourceId,()=>!cancelled);
      if (value && !["queued", "running"].includes(value.transcription_status) && timer) clearInterval(timer);
    } catch (e) { if (!cancelled) callback.current.onError(e); } }
    void poll(); if (draft.value.asrId) timer = window.setInterval(poll, 3500);
    return () => { cancelled = true; if (timer) clearInterval(timer); };
  }, [active, draft.value.sourceId, draft.value.asrId, referenceId]);
  async function importSource(file?: File) {
    const requestId = draft.value.requestId || crypto.randomUUID();
    if (!draft.update(previous => ({ ...previous, requestId })) || storageBlocked) return;
    working(true); setMessage("");
    try {
      let result: { job: VideoDownloadJob };
      if (file) {
        const query = new URLSearchParams({ request_id: requestId, filename: file.name, allow_silent: "true" });
        const response = await fetch(`/api/media/video-imports?${query}`, { method: "POST", headers: { "Content-Type": file.type || "application/octet-stream" }, body: file });
        const value = await response.json(); if (!response.ok) throw new ApiError(response.status, value.error?.code, value.error?.message || "导入失败"); result = value;
      } else result = await api("/media/video-downloads", { method: "POST", body: JSON.stringify({ request_id: requestId, source_input: draft.value.input }) });
      if (!alive.current) return;
      setJob(result.job); draft.update(previous => ({ ...previous, downloadId: result.job.id, requestId: "" }));
    } catch (e) { if (alive.current) callback.current.onError(e); }
    finally { if (alive.current) working(false); }
  }
  async function transcribe() {
    if (!referenceId || busy || disabled || storageBlocked) return; working(true); setMessage("");
    try {
      let sid = draft.value.boundReference === referenceId ? draft.value.sourceId : "";
      if (!sid) {
        const id = jobId || await onPrepareJob();
        const prepared = await api<{ source: VideoSource }>(`/remix/jobs/${encodeURIComponent(id)}/scenario/source`, { method: "POST" });
        sid = prepared.source.id; setSource(prepared.source);
        if (!draft.update(p => ({ ...p, sourceId: sid, boundReference: referenceId, asrId: "", asrRequestId: "" }))) return;
      }
      const request = savedRef.current.boundReference === referenceId && savedRef.current.asrRequestId || crypto.randomUUID();
      if (!draft.update(p => ({ ...p, asrRequestId: request }))) return;
      if (!await confirmTaskFee({ scope: 'video', source_id: sid, request_id: request, operations: ['speech_transcribe'] }, '提取视频原文')) return;
      const result = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(sid)}/transcriptions`, { method: "POST", body: JSON.stringify({ request_id: request }) });
      if (alive.current) { draft.update(previous => ({ ...previous, asrId: result.job.id, asrRequestId: '' })); setMessage(result.job.stage); }
    } catch (e) { if (alive.current) callback.current.onError(e); } finally { if (alive.current) working(false); }
  }
  async function cancel() {
    if (!draft.value.sourceId || !source?.transcription_job_id) return;
    try { await api(`/media/video-sources/${draft.value.sourceId}/transcriptions/${source.transcription_job_id}/cancel`, { method: "POST" }); await refreshSource(draft.value.sourceId,()=>alive.current); }
    catch (e) { callback.current.onError(e); }
  }
  const same = draft.value.boundReference === referenceId && source?.id===draft.value.sourceId;
  const processing = same && source && ["queued", "running"].includes(source.transcription_status);
  return <div className="replica-source">
    {!jobId && <details open={scenario === "viral" ? !referenceId : undefined}><summary>上传视频或粘贴分享文字</summary><div className="replica-import"><label className="secondary replica-file">上传参考视频<input type="file" accept="video/*" disabled={disabled || busy || storageBlocked} onChange={e => { const f = e.target.files?.[0]; if (f) void importSource(f); e.target.value = ""; }} /></label>
      <textarea aria-label="视频分享文字" value={draft.value.input} disabled={disabled || busy} onChange={e => draft.update(previous => ({ ...previous, input: e.target.value, requestId: "" }))} placeholder="粘贴完整分享文字或视频链接" rows={2} />
      <button type="button" className="secondary" disabled={disabled || busy || storageBlocked || !draft.value.input.trim()} onClick={() => void importSource()}>读取视频</button></div></details>}
    {job && <p role="status">{job.stage}{job.error?.message ? ` · ${job.error.message}` : ""}</p>}{message && <p role="status">{message}</p>}
    {allowTranscript && referenceId && <button type="button" className="secondary" disabled={disabled || busy || storageBlocked || !!processing} onClick={() => void transcribe()}>{processing ? "正在提取原文…" : "提取视频原文"}</button>}
    {processing && <button type="button" className="secondary" onClick={() => void cancel()}>停止提取</button>}
    {storageBlocked && <p className="alert error">参考输入未能保存，请先重新读取草稿。<button type="button" onClick={() => draft.reload()}>重新读取</button></p>}
  </div>;
}
