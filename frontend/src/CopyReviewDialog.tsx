import RawModelOutput from "./RawModelOutput";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ApiError, type CreationData } from "./api";
import { countCopyWords, writingApi, type CopyReview, type CopyRisk } from "./writing-api";
import "./writing-tools.css";

export interface CopyReviewDialogProps {
  open: boolean;
  projectId: string;
  creation: CreationData;
  reviewId: string;
  onReviewIdChange: (id: string) => void;
  /** Includes local edits, changed rewrite inputs and an outdated editor. */
  sourceChanged: boolean;
  blocked: boolean;
  onClose: () => void;
  onAdopted: (revision: number) => Promise<void>;
  onAuthError: (error: unknown) => void;
}
const activeReview = (review: CopyReview | null) => Boolean(review && ["queued", "running"].includes(review.status));
const reviewStatus: Record<CopyReview["status"], string> = { queued: "等待开始", running: "AI 正在检查文案", completed: "检查已完成", failed: "检查失败", cancelled: "检查已取消", interrupted: "检查已中断" };
const severityNames = { low: "低风险提示", medium: "需核对", high: "重点核对" };

/** Offsets from the service count Unicode code points, never UTF-16 units. */
function HighlightedCopy({ body, risks }: { body: string; risks: CopyRisk[] }) {
  const points = Array.from(body);
  const valid = risks.filter(risk => Number.isInteger(risk.start) && Number.isInteger(risk.end) && risk.start >= 0 && risk.end > risk.start && risk.end <= points.length && points.slice(risk.start, risk.end).join("") === risk.quote);
  const boundaries = [...new Set([0, points.length, ...valid.flatMap(risk => [risk.start, risk.end])])].sort((a, b) => a - b);
  const segments: ReactNode[] = [];
  for (let index = 0; index < boundaries.length - 1; index++) {
    const start = boundaries[index], end = boundaries[index + 1];
    const matches = valid.filter(risk => risk.start < end && risk.end > start);
    const text = points.slice(start, end).join("");
    segments.push(matches.length ? <mark key={start} tabIndex={0} title={matches.map(risk => `${risk.reason}\n建议：${risk.suggestion}`).join("\n")} data-severity={matches.some(risk => risk.severity === "high") ? "high" : matches.some(risk => risk.severity === "medium") ? "medium" : "low"}>{text}</mark> : text);
  }
  return <>{segments}</>;
}

/** Keep mounted while closed so pending requests and report IDs can be resumed. */
export default function CopyReviewDialog(props: CopyReviewDialogProps) {
  const { open, projectId, creation, reviewId, sourceChanged, blocked } = props;
  const callbacks = useRef(props);
  callbacks.current = props;
  const dialog = useRef<HTMLDialogElement>(null);
  const alive = useRef(true);
  const locked = useRef(false);
  const headingId = useId();
  const [review, setReview] = useState<CopyReview | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [authStopped, setAuthStopped] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [reload, setReload] = useState(0);
  const initialRequest = useRef<Promise<CopyReview> | null>(null);
  const startRequest = useRef<{ source: string; id: string } | null>(null);
  const adoptRequest = useRef<{ review: string; version: number; id: string } | null>(null);
  const sourceKey = `${creation.id}:${creation.version}:${creation.current_draft?.number}`;
  function fail(failure: unknown) {
    if (!alive.current) return;
    if (failure instanceof ApiError && isAuthenticationError(failure)) { setAuthStopped(true); callbacks.current.onAuthError(failure); }
    else { setError(failure instanceof Error ? failure : "检查暂时不可用，请重试。"); if (failure instanceof ApiError && failure.status === 409) setConflict(true); }
  }
  function receive(value: CopyReview) {
    if (!alive.current) return;
    setReview(value); callbacks.current.onReviewIdChange(value.id);
  }
  async function createReport() {
    const context = callbacks.current;
    const current = context.creation.current_draft;
    if (!current || context.sourceChanged || context.blocked) throw new Error("请先保存当前稿件并核对输入，再发起文案检查。");
    const key = `${context.creation.id}:${context.creation.version}:${current.number}`;
    if (startRequest.current?.source !== key) startRequest.current = { source: key, id: crypto.randomUUID() };
    const result = await writingApi.startReview({ request_id: startRequest.current.id, project_id: context.projectId, creation_id: context.creation.id, expected_version: context.creation.version, revision: current.number });
    startRequest.current = null;
    return result.review;
  }
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const element = dialog.current;
    if (!element) return;
    if (!open) { if (element.open) element.close(); return; }
    const trigger = document.activeElement;
    if (!element.open) element.showModal();
    return () => { element.close(); if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus(); };
  }, [open]);
  useEffect(() => {
    if (!open || reviewId || authStopped || blocked || sourceChanged) return;
    let stopped = false;
    setLoading(true); setError("");
    // Reopening during the initial request attaches to that same request.
    if (!initialRequest.current) initialRequest.current = writingApi.reviews(projectId).then(result => {
      const latest = [...result.items].sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
      return latest || createReport();
    });
    initialRequest.current.then(value => { if (!stopped) receive(value); }).catch(failure => {
      initialRequest.current = null; if (!stopped) fail(failure);
    }).finally(() => { if (!stopped && alive.current) setLoading(false); });
    return () => { stopped = true; };
  }, [open, reviewId, projectId, sourceKey, authStopped, blocked, sourceChanged, reload]);
  useEffect(() => {
    if (!open || !reviewId || authStopped) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    setLoading(true); setError("");
    async function read() {
      try {
        const result = await writingApi.review(reviewId);
        if (stopped || !alive.current) return;
        setReview(result.review); setLoading(false); setError("");
        if (activeReview(result.review)) timer = setTimeout(() => void read(), 2500);
      } catch (failure) { if (!stopped) { setLoading(false); fail(failure); } }
    }
    void read();
    return () => { stopped = true; clearTimeout(timer); };
  }, [open, reviewId, reload, authStopped]);

  async function startAgain() {
    if (locked.current || blocked || sourceChanged || authStopped || activeReview(review)) return;
    locked.current = true; setBusy("start"); setError(""); setConflict(false);
    try { receive(await createReport()); setReload(previous => previous + 1); }
    catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function restoreSavedReport() {
    if (!review || locked.current || authStopped) return;
    locked.current = true; setBusy("restore"); setError("");
    try { receive((await writingApi.retryReviewSave(review.id)).review); setReload(value => value + 1); }
    catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  async function cancel() {
    if (!review || locked.current || authStopped || !activeReview(review)) return;
    locked.current = true; setBusy("cancel"); setError("");
    try { receive((await writingApi.cancelReview(review.id)).review); setReload(previous => previous + 1); }
    catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  const current = creation.current_draft;
  const stale = Boolean(review && (review.stale || review.creation_id !== creation.id || review.source_creation_version !== creation.version || review.source_revision !== current?.number || review.source.body !== current?.body || review.source.title !== current?.title));
  const adopted = review?.adopted_revision != null;
  const hasRewrite = Boolean(review?.result && review.result.optimized_text !== review.source.body);
  const canAdopt = Boolean(review?.status === "completed" && review.result && hasRewrite && !stale && !sourceChanged && !blocked && !authStopped && !conflict && !adopted);
  async function adopt() {
    if (!review || locked.current || !canAdopt) return;
    locked.current = true; setBusy("adopt"); setError("");
    if (adoptRequest.current?.review !== review.id || adoptRequest.current.version !== creation.version) adoptRequest.current = { review: review.id, version: creation.version, id: crypto.randomUUID() };
    try {
      const result = await writingApi.adoptReview(review.id, { request_id: adoptRequest.current.id, expected_version: creation.version });
      receive(result.review);
      await callbacks.current.onAdopted(result.revision);
      if (alive.current) callbacks.current.onClose();
    } catch (failure) { fail(failure); }
    finally { locked.current = false; if (alive.current) setBusy(""); }
  }
  return <dialog ref={dialog} className="writing-dialog copy-review-dialog" aria-labelledby={headingId} onCancel={event => { event.preventDefault(); if (!busy) props.onClose(); }}>
    <header className="writing-dialog-heading"><div><h2 id={headingId}>AI 文案检查报告</h2><p>AI 建议供核对，请结合实际业务确认。</p></div><button type="button" className="writing-close" disabled={Boolean(busy)} onClick={props.onClose}>关闭</button></header>
    {error && <div className="writing-alert error" role="alert">{error}<button type="button" disabled={Boolean(busy)} onClick={() => setReload(value => value + 1)}>重新读取报告</button></div>}
    {!adopted && (stale || sourceChanged || conflict) && <div className="writing-alert warning" role="status">源稿或改写输入已有变化。此报告保留供查看，请保存最新稿件后重新检查。</div>}
    {adopted && <div className="writing-alert" role="status">已采用为第 {review?.adopted_revision} 版，仍需确认新稿。<button type="button" disabled={Boolean(busy)} onClick={() => {
      const revision = review?.adopted_revision;
      if (revision == null || locked.current) return;
      locked.current = true; setBusy("refresh");
      void callbacks.current.onAdopted(revision).then(() => { if (alive.current) callbacks.current.onClose(); }).catch(fail).finally(() => { locked.current = false; if (alive.current) setBusy(""); });
    }}>载入当前稿件</button></div>}
    {(loading && !review || busy === "start") ? <div className="copy-review-wait" role="status"><span className="writing-progress" /><h3>正在准备文案检查…</h3><p>关闭后可继续查看本次报告。</p></div> : review && activeReview(review) ? <div className="copy-review-wait" role="status"><span className="writing-progress" /><h3>{reviewStatus[review.status]}</h3><RawModelOutput text={review.raw_output} truncated={review.raw_output_truncated} /><p>正在核对表述，并整理可供比较的优化稿。</p><button type="button" className="writing-secondary" disabled={Boolean(busy)} onClick={() => void cancel()}>{busy === "cancel" ? "正在取消…" : "取消本次检查"}</button></div> : review?.status === "completed" && review.result ? <div className="copy-review-content">
      <div className="copy-review-columns"><section><div className="copy-review-section-heading"><h3><span className={`copy-risk-badge ${review.result.risks.length ? "has-risks" : ""}`}>{review.result.risks.length ? `${review.result.risks.length} 项提示` : "未列出风险"}</span>原文案分析</h3><small>第 {review.source_revision} 版</small></div><div className="copy-review-text"><HighlightedCopy body={review.source.body} risks={review.result.risks} /></div></section><section><div className="copy-review-section-heading"><h3>{hasRewrite ? "优化后文案" : "保留原文"}</h3><button type="button" className="writing-adopt" disabled={!canAdopt || Boolean(busy) || loading} onClick={() => void adopt()}>{busy === "adopt" ? "正在保存新版本…" : adopted ? "已采用" : "采用优化文案"}</button></div><div className="copy-review-text">{review.result.optimized_text}</div><small className="copy-review-count">{countCopyWords(review.result.optimized_text)} 字</small></section></div>
      <section className="copy-review-explanation"><h3>AI 检查说明</h3><p>{review.result.explanation.replaceAll("source.body", "当前文案").replaceAll("source.title", "文案标题").replaceAll("optimized_text", "优化文案")}</p></section>
      {review.result.risks.length > 0 && <details className="copy-review-risks"><summary>查看逐项提示与修改建议</summary><ol>{review.result.risks.map((risk, index) => <li key={`${risk.start}:${risk.end}:${index}`}><strong>{severityNames[risk.severity]} · “{risk.quote}”</strong><p>{risk.reason}</p><p>建议：{risk.suggestion}</p></li>)}</ol></details>}
    </div> : review ? <div className="copy-review-wait"><h3>{reviewStatus[review.status]}</h3><RawModelOutput text={review.raw_output} truncated={review.raw_output_truncated} /><p>{review.error?.message || "原稿和历史版本仍保留，可以重新发起检查。"}</p>{review.can_retry_save && <button type="button" className="secondary" disabled={!!busy || authStopped} onClick={() => void restoreSavedReport()}>恢复保存已有报告</button>}</div> : !loading && <p className="writing-muted">请先保存当前稿件，再发起检查。</p>}
    <footer className="copy-review-footer"><span>{review ? `${review.model || "当前模型"} · ${new Date(review.created_at).toLocaleString("zh-CN", { hour12: false })}` : ""}</span>{review && !activeReview(review) && <button type="button" className="writing-secondary" disabled={Boolean(busy) || loading || sourceChanged || blocked || authStopped} onClick={() => void startAgain()}>重新检查当前稿</button>}</footer>
  </dialog>;
}
