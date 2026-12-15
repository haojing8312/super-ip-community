import { isAuthenticationError } from "./feedback-policy";
import { useTaskSpeechFees } from './task-speech-fees';
import { useScopedError, useTransientNotice } from "./Notifications";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, type VideoSource, type VideoSourceText, type VideoCopyProjectDetail, type VideoCopyProject, type VideoCopyRun, type VideoTranscriptionJob } from "./api";
import { useLocalDraft } from "./localDraft";
import { countCopyWords } from "./writing-api";
import { rewriteSectionProgress } from "./rewrite-length";
import AsyncTaskNotice from "./AsyncTaskNotice";
import type { AutomationInput, AutomationSource } from "./workflow-automation-api";
import "./workflow-source-script.css";

export type ScriptPreparation = { sourceId: string; busy: boolean; source: AutomationSource | null; issue: string };
type Options = Pick<AutomationInput["direction"], "rewrite_mode" | "expected_profile_version" | "instructions" | "product" | "selling_points" | "audience" | "target_words">;
type Result = { binding: string; title: string; targetWords?: number | null; manuscript: NonNullable<Extract<AutomationSource, { kind: "text" }>["manuscript"]> };
type Draft = { projectRequest: string; projectId: string; transcriptionRequest: string; transcriptionId: string;
  runRequest: string; runId: string; phase: "idle" | "extract" | "rewrite"; binding: string; options?: Options;
  original: string; body: string; previousBody: string; originalTextId?: string; extractionOnly?: boolean;
  flowVersion?: 2; extractRequest?: string; scriptProject?: boolean;
  rewriteText?: Pick<VideoSourceText, "id" | "version">;
  scriptSave?: { request_id: string; expected_version: number; expected_creation_id: string | null; expected_creation_version: number | null; body: string; approve: false };
  result?: Result; previousResult?: Result; request?: { request_id: string; candidate_mode: true; rewrite_mode: string; expected_profile_version?: number; expected_project_version?: number } };
const initial = (): Draft => ({ flowVersion: 2, projectRequest: crypto.randomUUID(), projectId: "", transcriptionRequest: "", transcriptionId: "", runRequest: "", runId: "", phase: "idle", binding: "", original: "", body: "", previousBody: "" });
const valid = (value: unknown): value is Draft => !!value && typeof value === "object"
  && ["projectRequest", "projectId", "transcriptionRequest", "transcriptionId", "runRequest", "runId", "binding", "original", "body", "previousBody"].every(key => typeof (value as Record<string, unknown>)[key] === "string")
  && ["idle", "extract", "rewrite"].includes((value as Draft).phase)
  && ((value as Draft).extractionOnly === undefined || typeof (value as Draft).extractionOnly === "boolean")
  && ((value as Draft).originalTextId === undefined || typeof (value as Draft).originalTextId === "string");

export default function WorkflowSourceScript({ userId, source, active, disabled, preparationBlocked, options, onState, onAuthError, taskId, extractionRequest, children }: {
  taskId?: string;
  userId: string; source: VideoSource; active: boolean; disabled: boolean; options: Options;
  preparationBlocked?: boolean;
  extractionRequest?: string; children?: import("react").ReactNode;
  onState: (value: ScriptPreparation | null) => void; onAuthError: (error: unknown) => void;
}) {
  const draft = useLocalDraft<Draft>({ userId, kind: taskId ? `workflow-task-script:${taskId}:${source.id}` : `workflow-source-script:${source.id}`, initialValue: initial, validate: valid });
  const latest = useRef(draft.value); latest.current = draft.value;
  const [busy, setBusy] = useState(false), [error, setError] = useScopedError(), [progress, setProgress] = useState("");
  const [longOriginal, setLongOriginal] = useState<{ sourceId: string; textId: string; text: string; edited?: string } | null>(null);
  const [, setNotice] = useTransientNotice(active);
  const confirmTaskFee = useTaskSpeechFees(active);
  const alive = useRef(true), locked = useRef(false), stopping = useRef(false), activeRef = useRef(active); activeRef.current = active;
  const binding = JSON.stringify({ sourceId: source.id, options });
  const blocked = draft.status.state === "conflict" || draft.status.state === "error";
  const isBusy = busy || draft.value.phase !== "idle";
  const original = draft.value.original || (longOriginal?.sourceId === source.id && longOriginal.textId === draft.value.originalTextId ? longOriginal.text : "");
  const body = draft.value.extractionOnly ? longOriginal?.edited ?? original : draft.value.body;
  const patch = (value: Partial<Draft>) => {
    if (!alive.current) return false;
    const next = { ...latest.current, ...value };
    if (!draft.update(next)) return false;
    latest.current = next; return true;
  };
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!active || draft.value.original || !draft.value.originalTextId) return;
    const controller = new AbortController(), textId = draft.value.originalTextId;
    void api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(source.id)}`, { signal: controller.signal }).then(value => {
      const text = value.source.texts.find(item => item.id === textId);
      if (!text) throw new Error("完整文字稿暂未读取，请重新读取原视频资料。");
      if (!controller.signal.aborted) setLongOriginal({ sourceId: source.id, textId, text: text.text });
    }).catch(reason => { if (!controller.signal.aborted) setError(reason); });
    return () => controller.abort();
  }, [active, source.id, draft.value.original, draft.value.originalTextId]);
  useEffect(() => {
    const result = draft.value.result;
    onState({ sourceId: source.id, busy: isBusy, issue: blocked ? draft.status.message : Array.from(body).length > 30000 ? "当前稿件超过本次制作支持的30000字，请选取需要的内容；完整原文已保留。" : result && !body.trim() ? "口播稿不能为空。" : !result ? "请先解析并提取文字稿。" : "",
      source: result && !blocked ? { kind: "text", title: result.title, body, manuscript: result.manuscript } : null });
  }, [source.id, isBusy, blocked, body, draft.value.result, draft.status.message, onState]);
  useEffect(() => () => onState(null), [onState]);

  async function prepare(resume = false, action: "extract" | "rewrite" = "rewrite") {
    if (locked.current || blocked || !active || disabled || preparationBlocked && action === "rewrite" && !resume) return;
    locked.current = true; stopping.current = false; setBusy(true); setError("");
    try {
      if (!resume && !patch({ flowVersion: 2, phase: action, binding, options, runRequest: "", runId: "", request: undefined,
        scriptSave: undefined, rewriteText: undefined, ...(action === "extract" ? { extractRequest: extractionRequest } : {}) })) return;
      const chosen = latest.current.options || options;
      if (latest.current.flowVersion === 2 && latest.current.phase === "rewrite" && !latest.current.scriptProject) {
        if (latest.current.projectId && !patch({ projectId: "", projectRequest: crypto.randomUUID() })) return;
        const created = await api<{ project: VideoCopyProject }>("/video-copy/manual-projects", { method: "POST", body: JSON.stringify({ request_id: latest.current.projectRequest, title: referenceTitle(source).slice(0, 300), body: latest.current.body }) });
        if (!patch({ projectId: created.project.id, scriptProject: true })) return;
      } else if (!latest.current.projectId && latest.current.flowVersion !== 2) {
        const created = await api<{ project: VideoCopyProject }>("/video-copy/projects", { method: "POST", body: JSON.stringify({ request_id: latest.current.projectRequest, source_id: source.id }) });
        if (!patch({ projectId: created.project.id })) return;
      }
      if (!alive.current || !activeRef.current || stopping.current) return;
      const projectId = latest.current.projectId;
      if (latest.current.phase === "extract") {
        setProgress("正在提取文字稿…");
        let reference = (await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(source.id)}`)).source;
        let texts = reference.texts.filter(item => ["transcript", "user_correction"].includes(item.kind));
        if (!texts.length) {
          if (!latest.current.transcriptionRequest && !patch({ transcriptionRequest: crypto.randomUUID() })) return;
          if (!await confirmTaskFee({ scope: 'video', source_id: source.id, request_id: latest.current.transcriptionRequest,
            operations: ['speech_transcribe'] }, '解析视频')) { patch({ phase: 'idle' }); return; }
          const result = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(source.id)}/transcriptions`, { method: "POST", body: JSON.stringify({ request_id: latest.current.transcriptionRequest, ...(projectId ? { origin_project_id: projectId } : {}) }) });
          if (!patch({ transcriptionId: result.job.id })) return;
          let job = result.job;
          while (["queued", "running"].includes(job.status) && alive.current && activeRef.current && !stopping.current) {
            setProgress("正在提取文字稿…");
            await new Promise(resolve => setTimeout(resolve, 800));
            job = (await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(source.id)}/transcriptions/${encodeURIComponent(job.id)}`)).job;
          }
          if (!alive.current || !activeRef.current || stopping.current) return;
          if (job.status !== "succeeded") { patch({ phase: "idle", transcriptionId: "", transcriptionRequest: "" }); throw new Error(job.error?.message || "文字提取未完成，请重试。"); }
          reference = (await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(source.id)}`)).source;
          texts = reference.texts.filter(item => ["transcript", "user_correction"].includes(item.kind));
        }
        const selected = texts.find(item => item.id === reference.selected_text_id) || texts.at(-1);
        if (!selected?.text.trim()) throw new Error("尚未提取到完整文字稿。");
        if (!alive.current || stopping.current) return;
        if (latest.current.flowVersion === 2) {
          const long = Array.from(selected.text).length > 30000;
          if (long) setLongOriginal({ sourceId: source.id, textId: selected.id, text: selected.text });
          patch({ original: long ? "" : selected.text, body: long ? "" : selected.text, originalTextId: selected.id,
            phase: "idle", extractionOnly: long, result: { binding, title: referenceTitle(source).slice(0, 300),
              manuscript: { source_id: source.id, text_id: selected.id, text_version: selected.version } } });
          setProgress(""); return;
        }
        if (Array.from(selected.text).length > 30000) {
          setLongOriginal({ sourceId: source.id, textId: selected.id, text: selected.text });
          // The complete text is durable in the source store. Keep only its
          // reference in localStorage so long drafts cannot exhaust its quota.
          patch({ original: "", originalTextId: selected.id, phase: "idle", extractionOnly: true, result: undefined });
          setProgress(""); return;
        }
        if (!patch({ original: selected.text, originalTextId: selected.id })) return;
        const detail = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`);
        await api(`/video-copy/projects/${encodeURIComponent(projectId)}/inputs`, { method: "PUT", body: JSON.stringify({ expected_version: detail.project.version,
          source_id: source.id, text_id: selected.id, style: chosen.instructions || "", audience: chosen.audience || "",
          product: chosen.product || "", selling_points: chosen.selling_points || "", target_seconds: null, target_words: chosen.target_words ?? null }) });
        const request = { request_id: crypto.randomUUID(), candidate_mode: true as const, rewrite_mode: chosen.rewrite_mode || "preserve",
          ...(chosen.expected_profile_version !== undefined ? { expected_profile_version: chosen.expected_profile_version } : {}) };
        if (!patch({ original: selected.text, phase: "rewrite", request, runRequest: request.request_id, runId: "" })) return;
      }
      if (!alive.current || !activeRef.current || stopping.current) return;
      if (latest.current.flowVersion === 2 && !latest.current.request) {
        if (!latest.current.body.trim() || latest.current.extractionOnly) throw new Error("请先填写可用于制作的口播稿。");
        const reference = (await api<{ source: VideoSource }>(`/media/video-sources/${encodeURIComponent(source.id)}`)).source;
        const selected = reference.texts.find(item => item.id === latest.current.originalTextId);
        if (!selected) throw new Error("原文版本暂不可用，当前稿件已保留。");
        if (!alive.current || !activeRef.current || stopping.current) return;
        // Save current copy through the shared manual-writing service. Never
        // turn an AI draft into a correction of the shared video's original text.
        if (!latest.current.scriptSave) {
          const detail = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`);
          const updated = await api<{ project: VideoCopyProject }>(`/video-copy/projects/${encodeURIComponent(projectId)}/inputs`, { method: "PUT", body: JSON.stringify({ expected_version: detail.project.version,
            style: chosen.instructions || "", audience: chosen.audience || "", product: chosen.product || "",
            selling_points: chosen.selling_points || "", target_seconds: null, target_words: chosen.target_words ?? null }) });
          if (!alive.current || !activeRef.current || stopping.current) return;
          if (!patch({ scriptSave: { request_id: crypto.randomUUID(), expected_version: updated.project.version,
            expected_creation_id: detail.creation?.id || null, expected_creation_version: detail.creation?.version || null,
            body: latest.current.body, approve: false } })) return;
        }
        const saved = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}/script`, { method: "POST", body: JSON.stringify(latest.current.scriptSave) });
        if (!alive.current || !activeRef.current || stopping.current) return;
        const request = { request_id: crypto.randomUUID(), candidate_mode: true as const, rewrite_mode: chosen.rewrite_mode || "preserve",
          expected_project_version: saved.project.version,
          ...(chosen.expected_profile_version !== undefined ? { expected_profile_version: chosen.expected_profile_version } : {}) };
        if (!patch({ request, runRequest: request.request_id, rewriteText: { id: selected.id, version: selected.version } })) return;
      }
      if (!alive.current || !activeRef.current || stopping.current) return;
      if (!latest.current.runId) {
        const result = await api<{ run: VideoCopyRun }>(`/video-copy/projects/${encodeURIComponent(projectId)}/rewrite`, { method: "POST", body: JSON.stringify(latest.current.request) });
        if (!patch({ runId: result.run.id })) return;
      }
      let run = (await api<{ run: VideoCopyRun }>(`/video-copy/runs/${encodeURIComponent(latest.current.runId)}`)).run;
      while (["queued", "running"].includes(run.status) && alive.current && activeRef.current && !stopping.current) {
        setProgress([rewriteSectionProgress(run.meaning_plan?.length_sections), run.stage === "understanding" ? "正在整理原稿内容…" : run.stage === "reviewing" ? "正在核对文案…" : run.preview_body ? `正在改写，已收到 ${countCopyWords(run.preview_body)} 字…` : "正在改写文案…"].filter(Boolean).join(" · "));
        await new Promise(resolve => setTimeout(resolve, 500));
        run = (await api<{ run: VideoCopyRun }>(`/video-copy/runs/${encodeURIComponent(run.id)}`)).run;
      }
      if (!alive.current || !activeRef.current || stopping.current) return;
      if (run.status !== "completed" || !run.candidate?.body) { patch({ phase: "idle" }); throw new Error(run.error?.message || "改写未完成，已有文字已保留。"); }
      const detail = await api<VideoCopyProjectDetail>(`/video-copy/projects/${encodeURIComponent(projectId)}`);
      if (!detail.creation || detail.run?.id !== run.id) throw new Error("改写稿已有新的版本，请重新读取。");
      patch({ body: run.candidate.body, previousBody: latest.current.body, previousResult: latest.current.result, phase: "idle", extractionOnly: false, result: {
        binding: latest.current.binding, title: (referenceTitle(source) || "口播稿").slice(0, 300), targetWords: run.inputs?.target_words,
        manuscript: latest.current.flowVersion === 2 && latest.current.rewriteText
          ? { source_id: source.id, text_id: latest.current.rewriteText.id, text_version: latest.current.rewriteText.version, rewrite_run_id: run.id }
          : { project_id: projectId, project_version: detail.project.version, run_id: run.id, creation_id: detail.creation.id, creation_version: detail.creation.version } } });
      setProgress("");
    } catch (reason) {
      if (alive.current) {
        setProgress("");
        setError(reason instanceof Error ? reason : "文案处理未完成，请继续读取原任务。");
        if (reason instanceof ApiError && isAuthenticationError(reason)) onAuthError(reason);
        if (!(reason instanceof ApiError) || [400, 404, 405, 409, 422].includes(reason.status)) patch({ phase: "idle" });
      }
    } finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  async function stop() {
    stopping.current = true;
    try {
      if (latest.current.flowVersion === 2 && ((!latest.current.runId && latest.current.phase === "rewrite" && latest.current.request)
        || (!latest.current.transcriptionId && latest.current.phase === "extract" && latest.current.transcriptionRequest))) {
        setProgress("已停止等待，请继续读取原任务确认结果。"); return;
      }
      if (!latest.current.runId && latest.current.phase === "rewrite" && latest.current.request) {
        const result = await api<{ run: VideoCopyRun }>(`/video-copy/projects/${encodeURIComponent(latest.current.projectId)}/rewrite`, { method: "POST", body: JSON.stringify(latest.current.request) });
        patch({ runId: result.run.id });
      }
      if (!latest.current.transcriptionId && latest.current.phase === "extract" && latest.current.transcriptionRequest) {
        const result = await api<{ job: VideoTranscriptionJob }>(`/media/video-sources/${encodeURIComponent(source.id)}/transcriptions`, { method: "POST", body: JSON.stringify({ request_id: latest.current.transcriptionRequest, origin_project_id: latest.current.projectId }) });
        patch({ transcriptionId: result.job.id });
      }
      if (latest.current.runId && latest.current.phase === "rewrite") await api(`/video-copy/runs/${encodeURIComponent(latest.current.runId)}/cancel`, { method: "POST" });
      else if (latest.current.transcriptionId && latest.current.phase === "extract") await api(`/media/video-sources/${encodeURIComponent(source.id)}/transcriptions/${encodeURIComponent(latest.current.transcriptionId)}/cancel`, { method: "POST" });
      patch({ phase: "idle", transcriptionId: "", transcriptionRequest: "" }); setProgress("");
    } catch (reason) { setError(reason instanceof Error ? reason : "暂未确认停止，请继续读取原任务。"); }
  }
  useEffect(() => { if (active && latest.current.phase !== "idle") void prepare(true); }, [active]);
  useEffect(() => {
    if (!active || disabled || blocked || locked.current || latest.current.phase !== "idle" || latest.current.result) return;
    if (extractionRequest && latest.current.extractRequest !== extractionRequest) void prepare(false, "extract");
    else {
      // Read-only restoration may reuse durable text, but never start new paid work.
      const selected = source.texts.find(item => item.id === source.selected_text_id && ["transcript", "user_correction"].includes(item.kind));
      if (selected) {
        const long = Array.from(selected.text).length > 30000;
        if (long) setLongOriginal({ sourceId: source.id, textId: selected.id, text: selected.text });
        patch({ flowVersion: 2, original: long ? "" : selected.text, body: long ? "" : selected.text, originalTextId: selected.id,
          extractionOnly: long, result: { binding, title: referenceTitle(source).slice(0, 300), manuscript: { source_id: source.id, text_id: selected.id, text_version: selected.version } } });
      }
    }
  }, [active, disabled, blocked, extractionRequest, source.id]);
  return <section className="wa-source-script" aria-label="解析后的文案">
    <div className="wa-script-heading"><label htmlFor={`workflow-script-${source.id}`}>口播稿</label><div className="wa-script-actions">
      {draft.value.previousBody && <button type="button" className="text-button" disabled={isBusy || disabled || blocked} onClick={() => patch({ body: draft.value.previousBody, result: draft.value.previousResult || draft.value.result, previousBody: "", previousResult: undefined })}>撤销改写</button>}
      <button type="button" className="secondary" disabled={disabled || preparationBlocked || isBusy || blocked || !body.trim() || Array.from(body).length > 30000} onClick={() => void prepare()}>{busy && draft.value.phase === "rewrite" ? "正在改写…" : "自动改写"}</button>
    </div></div>
    <textarea id={`workflow-script-${source.id}`} aria-label="口播稿" rows={7} value={body} disabled={disabled || blocked} readOnly={isBusy || !draft.value.result}
      placeholder="解析后，文字稿会直接显示在这里。" onChange={event => {
        const value = event.target.value;
        if (draft.value.extractionOnly && Array.from(value).length > 30000) setLongOriginal(previous => previous ? { ...previous, edited: value } : previous);
        else if (patch({ body: value, extractionOnly: false }) && latest.current.result) {
          // Publish the visible copy in the same input event, before a fast
          // subsequent click can read an older estimate/submission snapshot.
          onState({ sourceId: source.id, busy: false, issue: value.trim() ? "" : "口播稿不能为空。",
            source: { kind: "text", title: latest.current.result.title, body: value, manuscript: latest.current.result.manuscript } });
        }
      }} />
    <div className="wa-script-foot"><span>制作时使用框内稿件</span><span>{countCopyWords(body)} 字</span></div>
    <div className="wa-script-status"><AsyncTaskNotice label={error || (blocked ? draft.status.message : progress) || "文案处理状态"} scopeKey={`${userId}:${source.id}`} active={active && Boolean(progress || error || blocked)}>
      {progress && <p role="status">{progress}</p>}{error && <p className="wa-error" role="alert">{error}</p>}
      {blocked && <p className="wa-error" role="alert">{draft.status.message}</p>}
    </AsyncTaskNotice><div className="wa-script-actions wa-script-recovery">
      {!isBusy && !draft.value.result && <button type="button" className="text-button" disabled={disabled || blocked} onClick={() => void prepare(false, "extract")}>提取文字稿</button>}
      {isBusy && <button type="button" className="text-button" onClick={() => void stop()}>停止等待</button>}
      {!busy && draft.value.phase !== "idle" && <button type="button" className="text-button" disabled={disabled || blocked} onClick={() => void prepare(true)}>继续读取原任务</button>}
    </div></div>
    {children}
    {original && <details className="wa-original-script"><summary>查看原稿</summary>
      <div className="wa-script-actions"><button type="button" className="text-button" onClick={() => void navigator.clipboard.writeText(original).then(() => { setError(""); setNotice("完整文字稿已复制。"); }).catch(() => setError("复制未完成，请选中原文后按 Ctrl + C。"))}>复制完整文字稿</button>
        {draft.value.originalTextId && <a className="text-button" download href={`/api/media/video-sources/${encodeURIComponent(source.id)}/texts/${encodeURIComponent(draft.value.originalTextId)}/download`}>下载完整文字稿</a>}</div>
      <pre>{original}</pre></details>}
  </section>;
}
function referenceTitle(source: VideoSource) { return source.post_caption || source.original_filename || "参考视频口播稿"; }
