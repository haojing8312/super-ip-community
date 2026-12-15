import { isAuthenticationError } from "./feedback-policy";
import { useScopedError } from "./Notifications";
import { formatPoints } from "./points";
import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudTaskConfirmation } from "./cloud-task-confirmation";
import { cloudPointsChanged } from "./cloud-media-api";
import { importProductionAsset } from "./production-api";
import MediaPreview from "./MediaPreview";
import TaskNumber from "./TaskNumber";
import { referenceGenerationApi as generation, generationRunning, generationUncertain, generationStateLabel,
  type GenerationBatch, type GenerationState, type ReferenceJob } from "./reference-generation-api";
import "./reference-replacement.css";

type Mode = "person" | "product" | "both";
type Asset = { id: string; name: string; kind: string; version: number };
type Directory = { people: Asset[]; products: Asset[]; modes: { mode: Mode; label: string; enabled: boolean; unavailable_reason?: string }[] };
type Input = { expected_version: number; request_id: string; mode: Mode; person_asset_id?: string; product_asset_id?: string; retry_batch_id?: string };
type Props = { job: ReferenceJob; active: boolean; onAuthError: (e: unknown) => void; onChange: (job: ReferenceJob) => void };
const names: Record<Mode, string> = { person: "换成我", product: "替换商品", both: "同时替换" };
const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body), signal: AbortSignal.timeout(300_000) });
const key = (id: string, name: string) => `superip:reference-replacement:${id}:${name}`;
function saved<T>(id: string, name: string): T | null {
  try { return JSON.parse(localStorage.getItem(key(id, name)) || "null"); } catch { return null; }
}
function remember(id: string, name: string, value: unknown) {
  try { if (value === null) localStorage.removeItem(key(id, name)); else localStorage.setItem(key(id, name), JSON.stringify(value)); }
  catch { throw new Error("无法保存本次提交状态，请检查本机存储后重试。"); }
}

export default function ReferenceReplacement({ job, active, onAuthError, onChange }: Props) {
  const confirm = useConfirmDialog(active);
  const [initial] = useState(() => saved<Input>(job.id, "quote"));
  const [mode, setMode] = useState<Mode>(initial?.mode || "person");
  const [person, setPerson] = useState(initial?.person_asset_id || "");
  const [product, setProduct] = useState(initial?.product_asset_id || "");
  const [directory, setDirectory] = useState<Directory | null>(null);
  const [state, setState] = useState<GenerationState | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useScopedError();
  const [loadError, setLoadError] = useScopedError();
  const [pending, setPending] = useState(() => saved<string>(job.id, "pending") || "");
  const mounted = useRef(true), locked = useRef(false), restored = useRef(Boolean(initial));
  const personFile = useRef<HTMLInputElement>(null), productFile = useRef<HTMLInputElement>(null);
  const controller = useRef<AbortController | null>(null);
  const latest = useRef(job); latest.current = job;
  const callbacks = useRef({ onChange, onAuthError }); callbacks.current = { onChange, onAuthError };
  const batches = (state?.history || []).filter(b => b.replacement);
  const blocked = batches.some(b => b.confirmed_at && (generationRunning(b.status) || generationUncertain(b.status))) || job.status === "running";
  const route = directory?.modes.find(m => m.mode === mode);
  const needsPerson = mode !== "product", needsProduct = mode !== "person";
  function fail(reason: unknown) {
    if (!mounted.current) return;
    if (reason instanceof ApiError && isAuthenticationError(reason)) callbacks.current.onAuthError(reason);
    else setError(reason instanceof Error ? reason : "操作未完成，请重试。");
  }
  async function loadDirectory() {
    const d = await api<Directory>("/remix/replacement/assets");
    if (mounted.current) setDirectory(d);
  }
  async function refresh() {
    const [result, detail] = await Promise.all([generation.state(job.id), api<{ job: ReferenceJob }>(`/remix/jobs/${encodeURIComponent(job.id)}`)]);
    if (!mounted.current) return;
    setState(result); setLoadError(""); callbacks.current.onChange(detail.job);
    const list = result.history.filter(b => b.replacement);
    if (!restored.current && list[0]?.replacement) {
      const selection = list[0].replacement.selection;
      setMode(selection.mode as Mode); setPerson(selection.person_asset_id || ""); setProduct(selection.product_asset_id || ""); restored.current = true;
    }
    const savedBatch = saved<string>(job.id, "pending");
    const current = list.find(b => b.id === savedBatch);
    if (current && ["succeeded", "failed", "partial", "cancelled"].includes(current.status)) {
      remember(job.id, "pending", null); setPending(""); cloudPointsChanged();
    }
  }
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; controller.current?.abort(); }; }, []);
  useEffect(() => { if (!active) controller.current?.abort(); }, [active]);
  useEffect(() => {
    if (!active) return;
    let stopped = false; let timer: ReturnType<typeof setTimeout>;
    void loadDirectory().catch(fail);
    async function poll() {
      try { await refresh(); }
      catch (e) { if (!stopped && mounted.current) { if (e instanceof ApiError && isAuthenticationError(e)) callbacks.current.onAuthError(e); else setLoadError("暂时无法读取生成进度，请稍后重试。"); } }
      if (!stopped) timer = setTimeout(() => void poll(), 5000);
    }
    void poll(); return () => { stopped = true; clearTimeout(timer); };
  }, [job.id, active]);

  async function upload(file: File, kind: "avatar_image" | "image") {
    if (locked.current || blocked) return;
    locked.current = true; setBusy("upload"); setError("");
    try {
      const result = await importProductionAsset(file, kind, file.name.replace(/\.[^.]+$/, ""));
      await loadDirectory(); if (!mounted.current) return;
      if (kind === "avatar_image") setPerson(result.asset.id); else setProduct(result.asset.id);
    } catch (e) { fail(e); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function recover(id: string) {
    if (locked.current) return;
    locked.current = true; setBusy("recover"); setError("");
    try { await generation.recover(job.id, id); await refresh(); }
    catch (e) { fail(e); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }
  async function generate(retryBatchId?: string) {
    const repair = retryBatchId ? batches.find(b => b.id === retryBatchId)?.replacement?.selection : undefined;
    const wantedMode = repair ? repair.mode as Mode : mode;
    const wantedPerson = repair ? repair.person_asset_id || "" : person;
    const wantedProduct = repair ? repair.product_asset_id || "" : product;
    const personNeeded = wantedMode !== "product", productNeeded = wantedMode !== "person";
    if (locked.current || blocked || pending || !directory?.modes.find(m => m.mode === wantedMode)?.enabled || (personNeeded && !wantedPerson) || (productNeeded && !wantedProduct)) return;
    locked.current = true; setBusy("quote"); setError("");
    if (repair) { setMode(wantedMode); setPerson(wantedPerson); setProduct(wantedProduct); }
    let batch: GenerationBatch | undefined;
    try {
      const sameInput = (b: GenerationBatch) => b.replacement?.selection.mode === wantedMode && (b.replacement.selection.person_asset_id || "") === (personNeeded ? wantedPerson : "") && (b.replacement.selection.product_asset_id || "") === (productNeeded ? wantedProduct : "");
      const newest = batches.find(sameInput);
      if (!retryBatchId && newest?.confirmed_at && ["failed", "partial"].includes(newest.status) && newest.model_code !== "rh-wan22-character-replace") retryBatchId = newest.id;
      const selection = { mode: wantedMode, ...(personNeeded ? { person_asset_id: wantedPerson } : {}), ...(productNeeded ? { product_asset_id: wantedProduct } : {}), ...(retryBatchId ? { retry_batch_id: retryBatchId } : {}) };
      let intent = saved<Input>(job.id, "quote");
      if (intent && JSON.stringify({ mode: intent.mode, ...(intent.person_asset_id ? { person_asset_id: intent.person_asset_id } : {}), ...(intent.product_asset_id ? { product_asset_id: intent.product_asset_id } : {}), ...(intent.retry_batch_id ? { retry_batch_id: intent.retry_batch_id } : {}) }) !== JSON.stringify(selection)) {
        const old = batches.find(b => b.request_id === intent!.request_id);
        if (old?.confirmed_at) throw new Error("请先查看上次提交的生成结果。");
        if (old) await generation.recover(job.id, old.id);
        intent = null;
      }
      const old = intent && batches.find(b => b.request_id === intent!.request_id);
      if (old?.confirmed_at) { remember(job.id, "pending", old.id); setPending(old.id); throw new Error("请先查看上次提交的生成结果。"); }
      if (old && (old.status === "cancelled" || !old.quote || !(Date.parse(old.quote.expiresAt || "") > Date.now() + 5000))) {
        if (old.status !== "cancelled") await generation.recover(job.id, old.id);
        intent = null;
      }
      if (!intent) {
        const fresh = await generation.state(job.id);
        intent = { expected_version: fresh.job_version, request_id: crypto.randomUUID(), ...selection };
        remember(job.id, "quote", intent);
      }
      const result = await api<GenerationState>(`/remix/jobs/${encodeURIComponent(job.id)}/replacement/quotes`, post(intent));
      batch = result.history.find(b => b.request_id === intent!.request_id);
      if (!batch?.quote || batch.status !== "quoted" || !batch.replacement) throw new Error("生成信息尚未准备完成，请继续查询本次请求。");
      setState(result); setBusy("confirm");
      const dialog = new AbortController(); controller.current = dialog;
      const accepted = await confirm({ ...cloudTaskConfirmation({ operation: "video_transform", quote: batch.quote,
        availablePoints: result.available_points, shotCount: batch.shots.length,
        durationSeconds: batch.shots.reduce((n, s) => n + s.duration_seconds, 0) }), signal: dialog.signal });
      if (!accepted || dialog.signal.aborted || !mounted.current) {
        if (mounted.current) { await generation.recover(job.id, batch.id); remember(job.id, "quote", null); await refresh(); }
        return;
      }
      remember(job.id, "pending", batch.id); setPending(batch.id); setBusy("submit");
      const submitted = await generation.submit(job.id, batch.id, String(batch.quote.points));
      if (!submitted.history.some(b => b.id === batch!.id && b.confirmed_at)) throw new Error("提交状态尚未确定，请继续查看原任务。");
      remember(job.id, "quote", null); cloudPointsChanged(); await refresh();
    } catch (e) { fail(e); }
    finally { locked.current = false; if (mounted.current) setBusy(""); }
  }

  return <section className="panel reference-replacement" aria-label="替换人物或商品">
    <h2>替换人物或商品</h2>
    <div className="replacement-modes" role="group" aria-label="替换内容">{(Object.keys(names) as Mode[]).map(value => <button type="button" key={value} aria-pressed={mode === value} disabled={Boolean(busy) || blocked || Boolean(pending)} onClick={() => { setMode(value); setError(""); }}>{names[value]}</button>)}</div>
    <fieldset disabled={Boolean(busy) || blocked || Boolean(pending)} className="replacement-inputs">
      {needsPerson && <div><label htmlFor={`replacement-person-${job.id}`}>自己的形象</label><select id={`replacement-person-${job.id}`} value={person} onChange={e => setPerson(e.target.value)}><option value="">选择形象</option>{directory?.people.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select><button type="button" className="text-button" onClick={() => personFile.current?.click()}>添加照片</button><input ref={personFile} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e => { const file = e.currentTarget.files?.[0]; e.currentTarget.value = ""; if (file) void upload(file, "avatar_image"); }}/></div>}
      {needsProduct && <div><label htmlFor={`replacement-product-${job.id}`}>商品图片</label><select id={`replacement-product-${job.id}`} value={product} onChange={e => setProduct(e.target.value)}><option value="">选择商品图</option>{directory?.products.map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select><button type="button" className="text-button" onClick={() => productFile.current?.click()}>添加商品图</button><input ref={productFile} type="file" accept="image/png,image/jpeg,image/webp" hidden onChange={e => { const file = e.currentTarget.files?.[0]; e.currentTarget.value = ""; if (file) void upload(file, "image"); }}/></div>}
    </fieldset>
    <p className="footnote">适合单人、单个商品的视频，最长180秒。本次替换画面并沿用原声音；画面内的字幕可能改变。</p>
    {route && !route.enabled && <p className="alert notice">{route.unavailable_reason}</p>}
    {(error || loadError) && <div className="alert error" role="alert"><p>{error || loadError}</p><button type="button" className="text-button" disabled={Boolean(busy)} onClick={() => { void loadDirectory().then(refresh).catch(fail); }}>重新读取</button></div>}
    <div className="reference-generation-actions"><button type="button" className="primary" disabled={Boolean(busy) || blocked || Boolean(pending) || !route?.enabled || (needsPerson && !person) || (needsProduct && !product)} onClick={() => void generate()}>{busy === "quote" ? "正在准备素材和生成信息…" : busy === "submit" ? "正在提交…" : busy === "upload" ? "正在添加…" : "生成视频"}</button>{blocked && <span role="status">正在处理，已完成的片段会保留。</span>}</div>
    {pending && !batches.some(b => b.id === pending) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recover(pending)}>查询上次生成</button>}
    {batches.length > 0 && <details className="replacement-records" open><summary>生成记录</summary>{batches.map(batch => <article key={batch.id} className="replacement-record">
      <div className="reference-generation-heading"><strong>{names[batch.replacement!.mode]}</strong><span className="status-tag">{generationStateLabel(batch.status)}</span></div>
      <TaskNumber label="生成编号" value={batch.business_number || batch.id}/>
      {generationUncertain(batch.status) && <button type="button" className="secondary" disabled={Boolean(busy)} onClick={() => void recover(batch.id)}>查询原任务</button>}
      {batch.confirmed_at && batch.model_code !== "rh-wan22-character-replace" && ["failed", "partial"].includes(batch.status) && <button type="button" className="secondary" disabled={Boolean(busy) || blocked || Boolean(pending)} onClick={() => void generate(batch.id)}>补全未完成片段</button>}
      {batch.replacement?.assembly.status === "failed" && <><p className="alert error">{batch.replacement.assembly.error?.message}</p><button type="button" className="secondary" disabled={Boolean(busy) || blocked} onClick={() => void recover(batch.id)}>重试合成</button></>}
      {batch.shots.map((shot, i) => <details key={shot.id}><summary>片段 {i + 1} · {generationStateLabel(shot.status)}</summary><TaskNumber label="云端编号" value={shot.execution?.businessNumber || shot.job_id || shot.cloud_job_id}/>{shot.error?.message && <p className="alert error">{shot.error.message}</p>}{shot.file_url && <MediaPreview src={shot.file_url} controls preload="metadata" aria-label={`替换片段 ${i+1}`}/>}</details>)}
    </article>)}</details>}
  </section>;
}
