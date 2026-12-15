import type { ManualScriptState } from "./ManualScriptStart";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { ApiError } from "./api";
import { articleApi, type Article, type ArticleSummary } from "./article-api";
import { isAuthenticationError } from "./feedback-policy";
import MediaPreview from "./MediaPreview";
import { useScopedError } from "./Notifications";
import "./article-source.css";

const inProgress = (status?: string) => status === "reading" || status === "downloading";
const fileUrl = (id: string) => `/api/material-catalog/items/${encodeURIComponent(id)}/file`;

export default function ArticleSourcePicker({ onAuthError, onImported, onOpenScript, onUseArticle, appliedArticle, onState, onBusyChange, restoreId }: {
  onAuthError: (reason: unknown) => void; onImported: () => void;
  onOpenScript?: (projectId: string, articleId: string) => void;
  restoreId?: string;
  onUseArticle?: (article: Article) => void;
  onState?: (state: ManualScriptState) => void;
  onBusyChange?: (busy: boolean) => void;
  appliedArticle?: { id: string; sha256: string };
}) {
  const [url, setUrl] = useState("");
  const [records, setRecords] = useState<ArticleSummary[]>([]);
  const [article, setArticle] = useState<Article | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const pending = useRef<{ url: string; id: string } | null>(null);
  const action = useRef(false);
  const alive = useRef(false);
  const callbacks = useRef({ onAuthError, onImported });
  callbacks.current = { onAuthError, onImported };

  function fail(reason: unknown) {
    if (!alive.current) return;
    setError(reason instanceof Error ? reason : "暂时无法读取网页，请重试。");
    if (reason instanceof ApiError && isAuthenticationError(reason)) callbacks.current.onAuthError(reason);
  }

  function show(value: Article) {
    if (!alive.current) return;
    setArticle(value);
    setRecords(rows => [value, ...rows.filter(row => row.id !== value.id)].slice(0, 12));
    setError("");
    if (!inProgress(value.status)) callbacks.current.onImported();
  }

  useEffect(() => {
    alive.current = true;
    const controller = new AbortController();
    const previousId = restoreId || appliedArticle?.id;
    if (previousId) {
      setBusy(true);
      void articleApi.get(previousId, controller.signal).then(result => {
        if (controller.signal.aborted) return;
        setArticle(result.article); setUrl(result.article.url);
      }).catch(reason => { if (!controller.signal.aborted) fail(reason); })
        .finally(() => { if (!controller.signal.aborted) setBusy(false); });
    }
    void articleApi.list(controller.signal).then(result => {
      if (controller.signal.aborted) return;
      setRecords(rows => [...rows, ...result.articles.filter(item => !rows.some(row => row.id === item.id))].slice(0, 12));
    }).catch(reason => { if (!controller.signal.aborted) fail(reason); });
    return () => { controller.abort(); alive.current = false; };
  }, []);

  const id = article?.id;
  const reading = inProgress(article?.status);
  useEffect(() => {
    if (!id || !reading) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      if (action.current) {
        timer = setTimeout(poll, 800);
        return;
      }
      try {
        const { article: result } = await articleApi.get(id!, controller.signal);
        if (!controller.signal.aborted && !action.current) show(result);
      } catch (reason) { if (!controller.signal.aborted) fail(reason); }
      if (!controller.signal.aborted) timer = setTimeout(poll, 800);
    }
    timer = setTimeout(poll, 400);
    return () => { controller.abort(); clearTimeout(timer); };
  }, [id, reading]);

  async function act(execute: () => Promise<{ article: Article }>) {
    if (action.current) return;
    action.current = true;
    setBusy(true);
    setError("");
    try { show((await execute()).article); }
    catch (reason) { fail(reason); }
    finally { action.current = false; if (alive.current) setBusy(false); }
  }

  function read(event?: FormEvent) {
    event?.preventDefault();
    const input = url.trim();
    if (!input || action.current || reading) return;
    if (pending.current?.url !== input) pending.current = { url: input, id: crypto.randomUUID() };
    const { id } = pending.current;
    void act(async () => {
      const result = await articleApi.start(input, id);
      if (alive.current) setUrl(result.article.url);
      pending.current = null;
      return result;
    });
  }

  async function openScript() {
    if (!alive.current || !canUse || !article?.snapshot || action.current || !onOpenScript) return;
    action.current = true;
    setBusy(true);
    setError("");
    try {
      const { project } = await articleApi.openScript(article.id, article.snapshot.sha256);
      if (alive.current) onOpenScript(project.id, article.id);
    } catch (reason) { fail(reason); }
    finally { action.current = false; if (alive.current) setBusy(false); }
  }

  const snapshot = article?.snapshot;
  const currentUrl = !!article && url.trim() === article.url;
  const canUse = !!snapshot?.complete && currentUrl && !busy;
  const openRef = useRef(openScript); openRef.current = openScript;
  useEffect(() => {
    onState?.({ canNext: canUse, busy, summary: currentUrl ? snapshot?.title || "" : "",
      statusText: reading ? "正在读取文章" : canUse ? "可使用这篇文章" : "请先读取文章",
      next: () => void openRef.current() });
  }, [canUse, currentUrl, snapshot?.title, busy, reading, onState]);
  useEffect(() => { onBusyChange?.(busy); return () => onBusyChange?.(false); }, [busy, onBusyChange]);
  const applied = !!appliedArticle && appliedArticle.id === article?.id && appliedArticle.sha256 === snapshot?.sha256;
  const mediaPreview = snapshot && snapshot.media.length > 0 && <div className="article-source-media" aria-label="文章素材预览">
    {snapshot.media.map((media, index) => <figure key={media.id}>
      {media.material && media.kind === "video" ? <MediaPreview controls preload="none" src={fileUrl(media.material.id)}
        poster={media.poster_material ? fileUrl(media.poster_material.id) : undefined} /> :
        (media.material || media.poster_material) && <img loading="lazy"
          src={fileUrl((media.material || media.poster_material)!.id)} alt={media.caption || `素材 ${index + 1}`} />}
      <figcaption>{media.caption || `素材 ${index + 1}`}{media.error && <p>{media.error}</p>}</figcaption>
    </figure>)}
  </div>;
  const embedded = Boolean(onUseArticle || onState);
  const urlField = <label>公众号或普通网页链接<input value={url} onChange={event => setUrl(event.target.value)} maxLength={4000}
    type="url" disabled={busy || reading} placeholder="https://" required onKeyDown={event => {
      if (embedded && event.key === "Enter" && !event.nativeEvent.isComposing) { event.preventDefault(); read(); }
    }} /></label>;
  const readButton = <button type={embedded ? "button" : "submit"} className="pd-primary" onClick={embedded ? () => read() : undefined}
    disabled={busy || reading || !url.trim()}>打开并读取</button>;
  return <section className="article-source" aria-label="文章和素材">
    {embedded ? <div className="article-source-entry">{urlField}{readButton}</div> : <form onSubmit={read}>{urlField}{readButton}</form>}
    {records.length > 0 && <label>最近读取<select value={currentUrl ? id : ""} disabled={busy || reading} onChange={event => {
      const record = records.find(item => item.id === event.target.value);
      if (record) { setUrl(record.url); void act(() => articleApi.get(record.id)); }
    }}><option value="" disabled>选择已读取的网页</option>
      {records.map(row => <option key={row.id} value={row.id}>{row.url}</option>)}</select></label>}
    {error && <p role="alert" className="pd-error-text">{error}</p>}
    {article && (currentUrl || reading) && <div className="article-source-status">
      <p role="status">{article.message}</p>
      {snapshot?.complete && onOpenScript && <button type="button" className="pd-secondary" disabled={busy}
        onClick={() => void openScript()}>{onState ? "使用这篇文章" : "打开讲解稿"}</button>}
      {snapshot?.complete && onUseArticle && !applied && <button type="button" className="pd-secondary" disabled={busy}
        onClick={() => onUseArticle(article)}>使用这篇文章</button>}
      {applied && onUseArticle && <button type="button" disabled={busy} onClick={() => onUseArticle(article)}>更新原文图片</button>}
      {onState && snapshot?.complete && snapshot.media.some(media => media.kind === "image") &&
        <span>如需使用原图，请选 16:9 横屏，在声音生成时勾选「用配音和原文图片剪辑」。</span>}
      {reading && <button type="button" className="pd-secondary" disabled={busy}
        onClick={() => void act(() => articleApi.action(article.id, "cancel"))}>停止读取</button>}
      {snapshot && ["partial", "cancelled", "interrupted", "failed"].includes(article.status) &&
        <button type="button" className="pd-secondary" disabled={busy}
          onClick={() => void act(() => articleApi.action(article.id, "resume"))}>继续读取缺失素材</button>}
    </div>}
    {snapshot && currentUrl && <>
      <details key={article?.id} open={!applied}><summary>{embedded ? "原文和素材预览" : "原文预览"} · {snapshot.title}</summary>
        {snapshot.author && <p>{snapshot.author}</p>}
        <div className="article-source-text">{snapshot.text}</div>
        {embedded && mediaPreview}
      </details>
      {!embedded && mediaPreview}
    </>}
  </section>;
}
