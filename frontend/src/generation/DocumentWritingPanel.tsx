import { isAuthenticationError } from "../feedback-policy";
import { useScopedError } from "../Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type CreationData } from "../api";
import { creationWritingApi, type WritingRequest, type WritingRun } from "../creation-writing-api";
import { useLocalDraft } from "../localDraft";
import { useConfirmDialog } from "../ConfirmDialog";
import RewriteProgress from "../RewriteProgress";
import TaskNumber from "../TaskNumber";
import { countCopyWords } from "../writing-api";
import GenerationStatus from "./GenerationStatus";
import { ScriptCandidate } from "./ScriptEditor";
import useRewriteCandidate from "./useRewriteCandidate";

type Saved = { modelPolicy: "fast" | "configured"; pending?: WritingRequest; lastRequest?: WritingRequest };
const validRequest = (value?: WritingRequest) => !value || typeof value.request_id === "string" && Number.isInteger(value.expected_version) && value.expected_version > 0 && ["fast", "configured"].includes(value.model_policy);
const valid = (value: unknown): value is Saved => !!value && typeof value === "object" && ["fast", "configured"].includes((value as Saved).modelPolicy) && validRequest((value as Saved).pending) && validRequest((value as Saved).lastRequest);
const running = (job?: WritingRun | null) => !!job && ["queued", "running"].includes(job.status);

export default function DocumentWritingPanel({ userId, creation, active, blocked, dirty, initialRun, onApplied, onAuthError, onBusyChange, onOpenSettings, onRecover }: {
  userId: string; creation: CreationData; active: boolean; blocked: boolean; dirty: boolean;
  onApplied: (action: "adopt" | "undo" | "discard") => Promise<void>; onAuthError: (error: unknown) => void; onBusyChange: (busy: boolean) => void;
  initialRun?: WritingRun | null; onOpenSettings?: () => void;
  onRecover?: (text: string) => void;
}) {
  const draft = useLocalDraft<Saved>({ userId, kind: `document-writing:${creation.id}`, initialValue: () => ({ modelPolicy: "configured" }), validate: valid });
  const [job, setJob] = useState<WritingRun | null>(initialRun?.creation_id === creation.id ? initialRun : null);
  const [submitting, setSubmitting] = useState(false), [loaded, setLoaded] = useState(!!initialRun);
  const [error, setError] = useScopedError();
  const [readError, setReadError] = useScopedError();
  const alive = useRef(true), locked = useRef(false);
  const latest = useRef({ draft, creation, onAuthError, onApplied, onBusyChange });
  latest.current = { draft, creation, onAuthError, onApplied, onBusyChange };
  const confirm = useConfirmDialog(active);
  const fail = useCallback((failure: unknown) => { if (!alive.current) return; setError(failure instanceof Error ? failure : "正文生成未完成，已有内容仍保留。"); if (failure instanceof ApiError && isAuthenticationError(failure)) latest.current.onAuthError(failure); }, []);
  const candidate = useRewriteCandidate({ userId, projectId: `creation:${creation.id}`, onError: fail, onApplied: async action => { await latest.current.onApplied(action); await refresh(); }, send: creationWritingApi.candidate });
  const refresh = useCallback(async () => {
    const saved = latest.current.draft.value;
    const request = saved.pending || saved.lastRequest;
    try {
      const result = await creationWritingApi.list(creation.id, request?.request_id);
      if (result.items.some(item => item.creation_id !== creation.id)) throw new Error("正文任务与当前稿件不一致，请重新读取。");
      const item = request ? result.items.find(item => item.request_id === request.request_id && item.source_version === request.expected_version) : result.items[0];
      if (saved.lastRequest && !saved.pending && !item) throw new Error("暂时无法读取原写稿任务，新的生成已暂停，请稍后重试。");
      if (!alive.current) return;
      setJob(item || null); setReadError(""); setLoaded(true);
      if (item && saved.pending) latest.current.draft.update(previous => ({ ...previous, pending: undefined, lastRequest: saved.pending }));
    } catch (failure) { if (alive.current) { setReadError(failure instanceof Error ? failure : "写稿任务读取失败，请重试。"); setLoaded(true); if (failure instanceof ApiError && isAuthenticationError(failure)) latest.current.onAuthError(failure); } }
  }, [creation.id]);
  useEffect(() => {
    alive.current = active;
    if (!active) { setSubmitting(false); return; }
    let cancelled = false; let timer: ReturnType<typeof setTimeout>;
    async function poll() { await refresh(); if (!cancelled) timer = setTimeout(() => void poll(), 1800); }
    void poll(); return () => { cancelled = true; alive.current = false; clearTimeout(timer); };
  }, [active, refresh]);
  const pending = !!draft.value.pending || !!candidate.pending;
  const mutating = submitting || candidate.busy || pending;
  useEffect(() => { latest.current.onBusyChange(active && mutating); return () => { latest.current.onBusyChange(false); }; }, [active, mutating]);
  const invalid = ["conflict", "error"].includes(draft.status.state) || candidate.blocked;
  async function submit(request?: WritingRequest) {
    if (locked.current || invalid || !active || blocked && !request) return;
    const value = request || { request_id: crypto.randomUUID(), expected_version: creation.version, model_policy: draft.value.modelPolicy };
    if (!draft.update(previous => ({ ...previous, pending: value }))) return;
    locked.current = true; setSubmitting(true); setError("");
    try {
      const result = await creationWritingApi.start(creation.id, value);
      if (!alive.current) return;
      setJob(result.run); draft.update(previous => ({ ...previous, pending: undefined, lastRequest: value }));
    } catch (failure) {
      if (alive.current) {
        if (failure instanceof ApiError && [400,404,409].includes(failure.status)) draft.update(previous => ({ ...previous, pending: undefined }));
        fail(failure);
      }
    } finally { locked.current = false; if (alive.current) setSubmitting(false); }
  }
  async function apply(action: "adopt" | "undo" | "discard") {
    if (!job || mutating || blocked || invalid) return;
    if (dirty && action !== "discard" && !await confirm({ title: action === "adopt" ? "使用候选正文？" : "恢复采用前的正文？", message: "当前未保存的编辑将被替换，请先复制需要保留的内容。", confirmLabel: action === "adopt" ? "使用候选正文" : "恢复原稿", cancelLabel: "继续编辑" })) return;
    await candidate.apply(job.id, action, creation.version, creation.version);
  }
  const proposal = job?.candidate;
  const adopted = proposal?.state === "adopted";
  const mismatch = proposal && (creation.is_context_stale || creation.version !== (adopted ? proposal.adopted_creation_version : proposal.base_creation_version));
  const action = creation.format === "script" ? "生成口播稿" : "生成文章";
  return <section className="panel generation-document-writing" aria-label="正文生成">
    <div className="pd-panel-heading"><h3>正文生成</h3><div className="ip-actions"><button type="button" className="primary" disabled={!loaded || !!readError || running(job) || mutating || blocked || invalid || creation.is_context_stale} onClick={() => void submit()}>{submitting ? "正在提交写稿…" : running(job) ? "正在生成正文…" : action}</button>
      {running(job) && <button type="button" className="secondary" disabled={submitting} onClick={() => { setSubmitting(true); void creationWritingApi.cancel(job!.id).then(value => { if (alive.current) setJob(value.run); }).catch(fail).finally(() => { if (alive.current) setSubmitting(false); }); }}>停止生成</button>}</div></div>
    <details><summary>生成设置</summary><label>使用模型<select aria-label="写稿模型" disabled={running(job) || mutating} value={draft.value.modelPolicy} onChange={event => draft.update(previous => ({ ...previous, modelPolicy: event.target.value as Saved["modelPolicy"] }))}><option value="configured">沿用 WorkBuddy 设置的模型</option><option value="fast">快速生成</option></select></label>{onOpenSettings && <button type="button" className="text-button" onClick={onOpenSettings}>打开生成设置</button>}</details>
    {!loaded && <p role="status">正在读取正文任务…</p>}
    {(error || readError || invalid) && <p className="alert error" role="alert">{error || readError || candidate.error || draft.status.message}<button type="button" className="text-button" onClick={() => { if (invalid) { draft.reload(); candidate.reload(); } else void refresh(); }}>重新读取</button></p>}
    {draft.value.pending && <p role="status">上次写稿提交尚未确认。<button type="button" className="secondary" disabled={submitting} onClick={() => void submit(draft.value.pending)}>核对原写稿任务</button></p>}
    {candidate.pending && <p role="status">上次正文操作尚未确认。<button type="button" className="secondary" disabled={candidate.busy} onClick={() => void candidate.recover()}>核对上次操作</button></p>}
    {running(job) && <RewriteProgress action="写稿" stage={job?.stage} startedAt={job?.started_at || job?.created_at} characters={countCopyWords(job?.preview_body || "")} />}
    {(running(job) || proposal && ["ready","adopted"].includes(proposal.state)) && <ScriptCandidate label="正文候选" adoptedLabel="已采用这份正文" title={creation.selected_topic?.title} body={running(job) ? job?.preview_body || "" : proposal?.body || ""} adopted={adopted}
      busy={running(job) || mutating} pending={blocked || invalid} reason={mismatch ? "正文或创作资料已经修改，这份候选仍保留，请核对后再使用。" : undefined}
      onAdopt={proposal?.state === "ready" ? () => void apply("adopt") : undefined} onDiscard={proposal?.state === "ready" ? () => void apply("discard") : undefined} onUndo={adopted && proposal?.base_revision ? () => void apply("undo") : undefined} />}
    {job && (job.status === "failed" || job.status === "cancelled" || job.status === "interrupted") && <GenerationStatus action={action} status={job.status} error={job.error?.message} active={active} />}
    {job && !running(job) && ["failed", "cancelled", "interrupted"].includes(job.status) && job.preview_body?.trim() && <section aria-label="已保留的部分正文"><h4>已保留的部分正文</h4><p>这段文字尚未完整生成，使用前请补全并核对。</p><textarea aria-label="已保留的正文" readOnly value={job.preview_body} />{onRecover && <button type="button" className="secondary" disabled={blocked || mutating || invalid} onClick={() => void (async () => { if (dirty && !await confirm({ title: "恢复已生成文字？", message: "当前有未保存的编辑，请先复制需要保留的内容。", confirmLabel: "恢复文字", cancelLabel: "继续编辑" })) return; if (alive.current) onRecover(job.preview_body!); })()}>恢复文字继续编辑</button>}</section>}
    {job && <details><summary>本次任务信息</summary><TaskNumber label="写稿编号" value={(job as WritingRun & { business_number?: string }).business_number || job.id} /></details>}
  </section>;
}
