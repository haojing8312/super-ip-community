import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import MediaPreview from "./MediaPreview";
import { useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import MediaDialog from "./MediaDialog";
import { useConfirmDialog } from "./ConfirmDialog";
import { contentCenterApi as service, type ContentItem, type PrepareRun } from "./content-center-api";

export default function ContentVideoImport({ initial, recording, onClose, onImported, canContinue = false, onAuthError }: {
  userId: string; initial?: ContentItem; recording?: {version:number;revision:number}; canContinue?: boolean; onClose: () => void;
  onImported: (item: ContentItem, next?: boolean) => Promise<void>; onAuthError: (error: unknown) => void;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState("");
  const [title, setTitle] = useState("");
  const [topic, setTopic] = useState(initial?.topic || "");
  const [direction, setDirection] = useState(initial?.direction || "");
  const [busy, setBusy] = useState(false); const lock = useRef(false); const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const [error, setError] = useScopedError();
  const [history, setHistory] = useState<PrepareRun[]>([]);
  const [selected, setSelected] = useState<PrepareRun | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const request = useRef({ signature: "", id: "" });
  const confirm = useConfirmDialog(true);
  const fail = (reason: unknown) => { if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason); else setError(reason instanceof Error ? reason : "操作未完成，请重试。"); };
  useEffect(() => { if (!file) { setPreview(""); return; } const url = URL.createObjectURL(file); setPreview(url); return () => URL.revokeObjectURL(url); }, [file]);
  useEffect(() => {
    if (!historyOpen) return;
    let alive = true; let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try { const result = await service.preparations(); if (alive) setHistory(result.items); if (selected) { const result = await service.preparation(selected.id); if (alive) setSelected(result.job); } }
      catch (reason) { if (alive) fail(reason); }
      if (alive) timer = setTimeout(() => void poll(), 2200);
    }
    void poll(); return () => { alive = false; clearTimeout(timer); };
  }, [historyOpen, selected?.id]);
  async function save(next: boolean) {
    if (!file || lock.current) return;
    lock.current = true; setBusy(true); setError("");
    const input = { ...(recording ? {recording_version:recording.version, recording_revision:recording.revision} : {}), title: title.trim() || initial?.title || file.name.replace(/\.mp4$/i, ""), body: initial?.body || "", tags: initial?.tags || [], topic, direction, archive_only: true, ...(initial ? { content_id: initial.id } : {}) };
    const signature = JSON.stringify([input, file.name, file.size, file.lastModified]);
    if (request.current.signature !== signature) request.current = { signature, id: crypto.randomUUID() };
    try { const result = await service.import({ ...input, request_id: request.current.id, file }); if (mounted.current) await onImported(result.item, next); }
    catch (reason) { if (mounted.current) fail(reason); }
    finally { lock.current = false; if (mounted.current) setBusy(false); }
  }
  async function oldAction(kind: "resume" | "stop" | "save") {
    if (!selected || lock.current) return;
    if (kind === "resume" && !await confirm({ title: "继续原任务？", message: "仅继续这条原视频的处理，不会替换新选择的视频。", summary: [{ label: "费用与余额", value: "未完成的文案生成会使用 WorkBuddy 账号额度，准确费用和余额暂无法读取，以实际计费为准" }, { label: "预计耗时", value: "暂无可靠估计" }], confirmLabel: "确认继续", cancelLabel: "取消" })) return;
    lock.current = true; setBusy(true); setError("");
    try {
      if (kind === "save") { if (request.current.signature !== `legacy:${selected.id}`) request.current = { signature: `legacy:${selected.id}`, id: crypto.randomUUID() }; const result = await service.savePreparation(selected.id, request.current.id); if (mounted.current) await onImported(result.item, canContinue); }
      else { const result = await (kind === "resume" ? service.resumePreparation(selected.id) : service.stopPreparation(selected.id)); setSelected(result.job); }
    } catch (reason) { if (mounted.current) fail(reason); }
    finally { lock.current = false; if (mounted.current) setBusy(false); }
  }
  return <MediaDialog title={recording ? "关联真人录制成片" : initial ? "导入新视频版本" : "导入原创视频"} onClose={() => { if (!busy) onClose(); }}>
    <form className="cc-form cc-import-form cc-video-import" onSubmit={e => { e.preventDefault(); void save(canContinue); }}>
      {error && <p className="cc-error" role="alert">{error}</p>}
      {recording&&<p className="cc-help">{initial?.title} · 已采用稿件第 {recording.revision} 版</p>}
      <fieldset disabled={busy}>
        <label className="cc-file-fields cc-pick-file"><strong>原创视频（MP4）</strong><span>{file ? "更换视频" : "选择本机视频"}</span><input aria-label="原创视频（MP4）" required={!file} type="file" accept="video/mp4,.mp4" onChange={e => { setFile(e.target.files?.[0] || null); e.target.value = ""; setError(""); }} /></label>
        {file && <><p className="cc-file-name">{file.name} · {(file.size / 1024 / 1024).toFixed(1)} MB</p><MediaPreview className="cc-import-video" src={preview} controls preload="metadata" aria-label="导入视频预览" /></>}
        <label>视频名称（选填）<input aria-label="视频名称" value={title} maxLength={180} onChange={e => setTitle(e.target.value)} placeholder={initial ? "留空沿用当前名称，发布标题稍后填写" : "留空使用文件名，发布标题稍后填写"} /></label>
        <details className="cc-archive-fields"><summary>归档信息（选填）</summary><div className="cc-form-row"><label>主题<input value={topic} maxLength={120} onChange={e => setTopic(e.target.value)} /></label><label>内容方向<input value={direction} maxLength={120} onChange={e => setDirection(e.target.value)} /></label></div></details>
        <div className="cc-actions"><button type="submit" className="primary" disabled={!file || busy}>{busy ? "正在保存并检查视频…" : canContinue ? "导入并继续" : "保存到内容库"}</button>{canContinue && <button type="button" className="secondary" disabled={!file || busy} onClick={() => void save(false)}>仅保存视频</button>}<button type="button" className="secondary" onClick={onClose}>取消</button></div>
      </fieldset>
      <p className="cc-help">先保存视频，再准备标题、简介和封面。原文件保留。</p>
      {!recording&&<details open={historyOpen} onToggle={e => setHistoryOpen(e.currentTarget.open)}><summary>此前的视频处理任务</summary>
        {history.map(job => <button type="button" key={job.id} className="secondary" onClick={() => setSelected(job)}>{job.original_filename || job.title || "视频处理"} · {job.stage}</button>)}
        {!history.length && <p className="cc-help">暂无此前的视频处理任务。</p>}
        {selected && <section><h3>{selected.original_filename || selected.title || "此前视频"}</h3><p role="status">{selected.stage}</p><p>任务编号：{selected.business_number || selected.id}</p>{selected.error && <p role="alert">{selected.error.message}</p>}
          {selected.result && <details><summary>查看已完成内容</summary><strong>{selected.result.candidate.title}</strong><p>{selected.result.candidate.description}</p><pre>{selected.result.transcript}</pre></details>}
          <div className="cc-actions">{["queued", "running"].includes(selected.status) ? <button type="button" className="secondary" disabled={busy} onClick={() => void oldAction("stop")}>停止原任务</button> : selected.status !== "succeeded" && <button type="button" className="secondary" disabled={busy} onClick={() => void oldAction("resume")}>继续原任务</button>}<button type="button" className="secondary" disabled={busy || ["queued", "running"].includes(selected.status)} onClick={() => void oldAction("save")}>保存原任务视频</button></div>
        </section>}
      </details>}
    </form>
  </MediaDialog>;
}
