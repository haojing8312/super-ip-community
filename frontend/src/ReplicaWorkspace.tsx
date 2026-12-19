import IndustryKit from "./viral/IndustryKit";
import ViralDirector from "./viral/ViralDirector";
import ViralCompare from "./viral/ViralCompare";
import { Analyze, Kit, readiness, Routes } from "./viral/ViralTools";
import { ReadFreshnessBoundary } from "./read-freshness";
import { ReadFeedback, useReadFeedback } from "./resource-read-state";
import { isAuthenticationError, isCancelled } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { cloudTaskConfirmation } from "./cloud-task-confirmation";
import CloudBillingNotice from "./CloudBillingNotice";
import { useLocalDraft } from "./localDraft";
import { formatPoints } from "./points";
import MediaPreview from "./MediaPreview";
import { FileDownloadLink } from "./LocalFileActions";
import TaskNumber from "./TaskNumber";
import { productionApi, type ProductionAsset } from "./production-api";
import { stableSignature } from "./production/types";
import { referenceGenerationApi, generationRunning, generationUncertain, generationStateLabel, type GenerationBatch, type GenerationState } from "./reference-generation-api";
import { emptyDirection, initialReplicaDraft, replicaApi, type ReplicaCapability, type ReplicaDraft, type ReplicaJob, type ReplicaRecipe, type ReplicaScenario } from "./replica-api";
import ReplicaSource from "./ReplicaSource";
import ReplicaAssets from "./ReplicaAssets";
import ReplicaScript from "./ReplicaScript";
import WalkingPromptEditor from "./WalkingPromptEditor";
import WalkingNarrationPanel from "./WalkingNarrationPanel";
import "./replica.css";
import { cloudMediaApi } from "./cloud-media-api";
import { sceneDefaults, sceneDescriptions, scenePrimary, sceneTitles } from "./video-scene-ui";

type CreateInput = Parameters<typeof replicaApi.create>[0];
type Saved = { jobId: string; referenceId: string; referenceName: string; form: ReplicaDraft; forms: Partial<Record<ReplicaRecipe, ReplicaDraft>>;
  creation?: CreateInput; pendingQuote?: { id: string; version: number }; pendingBatch?: string; original: string; writingKey?: string;
  drafts?: Record<string, { form: ReplicaDraft; forms: Saved["forms"]; writingKey?: string }> };
type Props = { onUseFilters?:(filters:{name:string;intent:string;negative:string})=>void;incomingTopic?:string;onDismissTopic?:()=>void;scenario: ReplicaScenario; active: boolean; userId: string; onAuthError: (e: unknown) => void;
  onEditVideo: (id: string) => void; onPrepareVideo: (id: string) => void; onVoiceManagement?: () => void; onBack?: () => void; initialJobId?: string; initialRequestKey?: string };
const title = (scenario: ReplicaScenario) => sceneTitles[scenario];
function RecipeOptions({ recipes, scenario, current, disabled, onChoose }: { recipes: ReplicaCapability[]; scenario: ReplicaScenario; current?: ReplicaRecipe; disabled: boolean; onChoose: (r: ReplicaRecipe) => void }) {
  const primary: readonly string[] = scenePrimary[scenario];
  const more = recipes.filter(r => !primary.includes(r.id));
  const buttons = (items: ReplicaCapability[]) => items.map(r => <button className={r.id === current ? "selected" : ""} type="button" key={r.id} aria-pressed={r.id === current} disabled={disabled} onClick={() => onChoose(r.id)}>{r.name}{!r.enabled && <small>暂不可用</small>}</button>);
  return <><div className="replica-recipes" role="group" aria-label="制作方式">{buttons(recipes.filter(r => primary.includes(r.id)))}</div>{more.length > 0 && <details className="replica-more-recipes" open={!!current && !primary.includes(current)}><summary>更多编辑方式</summary><div className="replica-recipes">{buttons(more)}</div></details>}</>;
}
const empty = (scenario: ReplicaScenario): Saved => ({ jobId: "", referenceId: "", referenceName: "", original: "", writingKey: crypto.randomUUID(), forms: {}, form: initialReplicaDraft(sceneDefaults[scenario]) });
function valid(v: unknown): v is Saved { const s = v as Saved; return !!s && typeof s.jobId === "string" && typeof s.referenceId === "string" && !!s.form?.roles && typeof s.form.recipe === "string" && typeof s.form.script === "string"; }

export default function ReplicaWorkspace(props: Props) { return <Workspace key={`${props.userId}:${props.scenario}`} {...props} />; }
function Workspace({ onUseFilters,incomingTopic,onDismissTopic,scenario, active, userId, onAuthError, onEditVideo, onPrepareVideo, onVoiceManagement, onBack, initialJobId, initialRequestKey }: Props) {
  const draft = useLocalDraft<Saved>({ userId, kind: `replica:${scenario}`, initialValue: () => empty(scenario), validate: valid });
  const confirm = useConfirmDialog(active);
  const [capabilities, setCapabilities] = useState<ReplicaCapability[]>([]), [assets, setAssets] = useState<ProductionAsset[]>([]);
  const [jobs, setJobs] = useState<ReplicaJob[]>([]), [job, setJob] = useState<ReplicaJob | null>(null), [state, setState] = useState<GenerationState | null>(null);
  const [busy, setBusy] = useState(""), [error, setError] = useScopedError(), [notice, setNotice] = useFeedbackNotice(active), [search, setSearch] = useState("");
  const [sourceBusy, setSourceBusy] = useState(false);
  const [narrationBusy, setNarrationBusy] = useState(false), [narrationIsReady, setNarrationIsReady] = useState(scenario !== "walking");
  const alive = useRef(true), current = useRef(draft.value); current.current = draft.value;
  const handled = useRef("");
  const selected = capabilities.find(r => r.id === draft.value.form.recipe);
  const isViral=scenario==="viral";
  const form=draft.value.form;
  const checks=isViral?readiness(form,draft.value.referenceId):[];
  const reference=assets.find(item=>item.id===draft.value.referenceId);
  const isWalking = scenario === "walking", hideSource = isWalking || scenario === "omni_reference" || form.recipe==="viral_max";
  const recipes = capabilities.filter(r => r.scenes.includes(scenario));
  const storageBlocked = ["error", "conflict"].includes(draft.status.state);
  const batches = state ? [...state.history, ...(state.batch ? [state.batch] : [])] : [];
  const running = batches.some(b => generationRunning(b.status) || b.shots.some(s => generationRunning(s.status)));
  const uncertain = batches.some(b => generationUncertain(b.status) || b.shots.some(s => generationUncertain(s.status)));
  const videoLocked = Boolean(busy || sourceBusy || running || uncertain || draft.value.pendingQuote || draft.value.creation || draft.value.pendingBatch) || storageBlocked;
  const locked = videoLocked || narrationBusy;
  useEffect(() => {
    if (active && isWalking && draft.status.state === "empty") draft.update(value => ({ ...value }));
  }, [active, isWalking, draft.status.state, draft.update]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const reads = useReadFeedback(`${userId}:${scenario}:${draft.value.jobId}`, active, () => refresh());
  const fail = useCallback((e: unknown) => { if (isCancelled(e) || (e as { readFeedbackManaged?: boolean })?.readFeedbackManaged && !isAuthenticationError(e)) return; if (!alive.current) return; if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e); else setError(e instanceof Error ? e : "操作未完成，请重试"); }, [onAuthError]);
  const loadAssets = useCallback(async () => {
    const [p, m] = await Promise.all([productionApi.assets(), productionApi.mediaAssets()]);
    const values: ProductionAsset[] = [...p.items, ...m.items];
    if (scenario === "walking") {
      try {
        const context = await cloudMediaApi.context();
        if (context.user_id !== userId) throw new ApiError(401, "invalid_session", "账号已变化，请重新打开当前页面。");
        for (const audio of context.jobs) if (audio.operation === "tts" && audio.status === "succeeded" && audio.local_asset_id) values.push({ id: audio.local_asset_id, kind: "reference_audio", version: 1, name: audio.speech_input?.text.slice(0, 38) || audio.name || "已生成配音", duration: audio.result?.durationSeconds ?? values.find(a => a.id === audio.local_asset_id)?.duration });
      } catch (e) { if (e instanceof ApiError && isAuthenticationError(e)) throw e; }
    }
    if (alive.current) setAssets([...new Map(values.map(a => [a.id, a])).values()]);
  }, [scenario, userId]);
  async function refresh(id = current.current.jobId) {
    if (!id) return;
    const [result, generation] = await Promise.all([reads.read(`job:${id}`, () => replicaApi.job(id)), reads.read(`generation:${id}`, () => referenceGenerationApi.state(id))]);
    if (!alive.current || current.current.jobId !== id) return;
    setJob(result.job); setState(generation); setJobs(old => [result.job, ...old.filter(j => j.id !== id)]);
    // A lost submit response must not keep an already finished batch locked.
    // Reading an uncertain or still quoted batch never authorizes another purchase.
    const pending = current.current.pendingBatch;
    const resolved = [...generation.history, ...(generation.batch ? [generation.batch] : [])].find(b => b.id === pending);
    const terminal = (status: string) => ["succeeded", "failed", "cancelled", "rejected", "not_submitted"].includes(status);
    if (pending && resolved && terminal(resolved.status) && resolved.shots.every(s => terminal(s.status))) {
      draft.update(p => p.jobId === id && p.pendingBatch === pending ? { ...p, pendingBatch: undefined } : p);
    }
  }
  useEffect(() => {
    if (!active) return; let cancelled = false;
    void Promise.allSettled([reads.read("capabilities", () => replicaApi.capabilities()), reads.read("assets", loadAssets), reads.read("jobs", () => replicaApi.jobs(scenario))]).then(results => {
      if (cancelled) return; const c = results[0], j = results[2];
      if (c.status === "fulfilled") setCapabilities(c.value.recipes); else fail(c.reason);
      if (j.status === "fulfilled") setJobs(j.value.items); else fail(j.reason);
      if (results[1].status === "rejected") fail(results[1].reason);
    }); return () => { cancelled = true; };
  }, [active, scenario, loadAssets, fail]);
  useEffect(() => {
    if (!active || !draft.value.jobId) return;
    let cancelled = false;
    const poll = () => { if (!cancelled) void refresh(draft.value.jobId).catch(fail); };
    poll(); const timer = window.setInterval(poll, running || uncertain ? 3500 : 12000);
    return () => { cancelled = true; clearInterval(timer); };
  }, [active, draft.value.jobId, running, uncertain]);
  function update(changes: Partial<ReplicaDraft>) {
    return draft.update(p => {
      const next = {...p.form,...changes};
      if (isViral && changes.roles) next.direction = {...(next.direction??emptyDirection()),authorized:false};
      return {...p,form:next};
    });
  }
  async function chooseReference(id:string,name:string) {
    const old=current.current;
    if(old.referenceId===id)return;
    if(isViral && old.referenceId && !await confirm({title:"更换参考视频？",message:"将移除绑定旧视频的定位标记和原文。保留分镜、台词和业务资料，换片后请复核时间。",confirmLabel:"更换参考视频",cancelLabel:"保留原片"}))return;
    if(!alive.current||current.current.referenceId!==old.referenceId)return;
    draft.update(p=>{
      if(!isViral)return {...p,referenceId:id,referenceName:name};
      function rebind(value:ReplicaDraft) {
        if(value.recipe==="viral_max")return value;
        return {...value,start_seconds:0,direction:{...(value.direction??emptyDirection()),marks:[],authorized:false}};
      }
      const forms=Object.fromEntries(Object.entries(p.forms).map(([key,value])=>[key,rebind(value)]));
      return {...p,referenceId:id,referenceName:name,original:"",writingKey:crypto.randomUUID(),forms,form:rebind(p.form)};
    });
  }
  function changeRecipe(recipe: ReplicaRecipe) {
    const spec = capabilities.find(r => r.id === recipe); if (!spec) return;
    if(recipe===current.current.form.recipe)return;
    if(isViral){
      const split=!!current.current.jobId && (recipe==="viral_max" || current.current.form.recipe==="viral_max");
      draft.update(p=>{
        const previous=p.forms?.[recipe];
        const fresh=initialReplicaDraft(recipe);
        const next=previous??{...fresh,facts:p.form.facts,direction:{...emptyDirection(),goal:p.form.direction?.goal??"",cta:p.form.direction?.cta??""}};
        return {...p,...(split?{jobId:"",creation:undefined,writingKey:crypto.randomUUID()}:{}),
          forms:{...p.forms,[p.form.recipe]:p.form},form:{...next,direction:{...(next.direction??emptyDirection()),authorized:false}}};
      });
      if(split){setJob(null);setState(null)}
      return;
    }
    const newReference = !!job && !job.reference.id && spec.reference;
    draft.update(p => ({ ...p, ...(newReference ? { jobId: "", creation: undefined } : {}), forms: { ...p.forms, [p.form.recipe]: p.form }, form: p.forms?.[recipe] || initialReplicaDraft(recipe) }));
    if (newReference) { setJob(null); setState(null); }
  }
  async function openJob(item: ReplicaJob) {
    if (locked) return;
    if (item.replica.scenario !== scenario) throw new Error("这项任务属于其他制作页面");
    draft.update(p => {
      const drafts = { ...p.drafts, ...(p.jobId ? { [p.jobId]: { form: p.form, forms: p.forms, writingKey: p.writingKey } } : {}) };
      return { ...empty(scenario), jobId: item.id, referenceId: item.reference.id || "", referenceName: item.reference.name,
        form: drafts[item.id]?.form || item.replica.draft, forms: drafts[item.id]?.forms || {}, writingKey: drafts[item.id]?.writingKey || item.id, drafts };
    });
    setJob(item); setState(null); setError(""); setNotice("");
  }
  useEffect(() => {
    const key = initialRequestKey || initialJobId;
    if (!active || !initialJobId || !key || handled.current === key) return;
    handled.current = key;
    if (locked) { setNotice.failure("请先完成或核对当前请求，再重新打开这项任务。"); return; }
    void replicaApi.job(initialJobId).then(result => { if (alive.current) return openJob(result.job); }).catch(fail);
  }, [active, initialJobId, initialRequestKey]);
  async function newTask() {
    if ((running || uncertain || current.current.pendingQuote || current.current.pendingBatch || current.current.creation) && !await confirm({ title: "开始新任务？", message: "上次任务和已提交的视频会保留在任务记录中，可重新打开查询。", confirmLabel: "开始新任务", cancelLabel: "留在当前任务" })) return;
    draft.update(p => ({ ...empty(scenario), drafts: { ...p.drafts, ...(p.jobId ? { [p.jobId]: { form: p.form, forms: p.forms, writingKey: p.writingKey } } : {}) } })); setJob(null); setState(null); setError(""); setNotice("");
  }
  async function persist(): Promise<ReplicaJob> {
    if (isViral && !hideSource && !current.current.referenceId) throw new Error("请先选择参考视频，或切换到多图成片。");
    let currentJob = job;
    if (!current.current.jobId) {
      const input = current.current.creation || { scenario, recipe: current.current.form.recipe, reference_asset_id: current.current.form.recipe==="viral_max"?null:current.current.referenceId || null, request_id: crypto.randomUUID(), brief: title(scenario) };
      if (!draft.update(p => ({ ...p, creation: input }))) throw new Error("请先恢复草稿保存后再开始");
      let result;
      try { result=await replicaApi.create(input); }
      catch(e) {
        if(isViral && e instanceof ApiError && e.status>=400 && e.status<500 && ![408,429].includes(e.status))draft.update(p=>({...p,creation:undefined}));
        throw e;
      }
      currentJob = result.job;
      draft.update(p => ({ ...p, jobId: result.job.id, creation: undefined })); setJob(result.job);
    } else {
      const latest=(await replicaApi.job(current.current.jobId)).job;
      if (isViral && currentJob && latest.version!==currentJob.version) throw new Error("任务已更新，请重新打开任务核对后保存。");
      currentJob=latest;
    }
    if (!currentJob) throw new Error("请先创建本次制作任务");
    const result = await replicaApi.save(currentJob.id, currentJob.version, current.current.form); setJob(result.job);
    return result.job;
  }
  async function generate() {
    if (busy || sourceBusy || narrationBusy || isWalking && !narrationIsReady || running || uncertain || current.current.pendingBatch || storageBlocked) return; setBusy("generate"); setError(""); setNotice("");
    try {
      let result: GenerationState;
      let expectedRequest=current.current.pendingQuote?.id;
      let jid = current.current.jobId;
      const pending = current.current.pendingQuote;
      if (pending && jid) result = await replicaApi.quote(jid, pending.version, pending.id);
      else {
        const saved = await persist(); jid = saved.id;
        const request = { id: crypto.randomUUID(), version: saved.version };
        if (!draft.update(p => ({ ...p, pendingQuote: request }))) throw new Error("本次准备状态未能保存，请先检查本机存储");
        expectedRequest=request.id;
        result = await replicaApi.quote(jid, request.version, request.id);
      }
      if (!alive.current) return; setState(result);
      const batch = result.batch;
      if(batch && (batch.job_id!==jid || batch.request_id!==expectedRequest || !batch.plan_current || batch.status!=="quoted")){
        throw new ApiError(409,"stale_quote","这份报价已变化，请核对当前任务和历史结果后再继续。");
      }
      if (!batch?.quote) throw new Error("尚未取得本次生成信息，请继续读取原任务");
      if (result.available_points == null) throw new Error("暂时无法读取余额，请重新读取后继续");
      if (!draft.update(p => ({ ...p, pendingQuote: undefined, pendingBatch: batch.id }))) throw new Error("本次准备状态未能保存");
      const accepted = await confirm(cloudTaskConfirmation({ operation: batch.quote.operation, quote: batch.quote, availablePoints: result.available_points, shotCount: 1, durationSeconds: batch.shots[0]?.duration_seconds ?? current.current.form.duration_seconds }));
      if (!accepted) { await referenceGenerationApi.recover(jid, batch.id); draft.update(p => ({ ...p, pendingBatch: undefined })); await refresh(jid); return; }
      if (!alive.current || current.current.jobId !== jid) return;
      if (!draft.update(p => ({ ...p, pendingBatch: batch.id }))) throw new Error("草稿已在其他窗口改变，请先重新读取并核对原任务");
      const submitted = await referenceGenerationApi.submit(jid, batch.id, batch.quote.points);
      setState(submitted); draft.update(p => ({ ...p, pendingBatch: undefined })); await refresh(jid);
    } catch (e) { fail(e); if (e instanceof ApiError && e.status >= 400 && e.status < 500 && ![408, 429].includes(e.status)) draft.update(p => ({ ...p, pendingQuote: undefined, creation: undefined })); }
    finally { if (alive.current) setBusy(""); }
  }
  async function recover(batchId: string) {
    if (!job || busy) return; setBusy("recover"); setError("");
    try { const result = await referenceGenerationApi.recover(job.id, batchId); setState(result); draft.update(p => ({ ...p, pendingBatch: undefined })); await refresh(job.id); }
    catch (e) { fail(e); } finally { if (alive.current) setBusy(""); }
  }
  async function adopt(batch: GenerationBatch) {
    if (!job || busy) return; if (dirty) { setError("制作设置已修改，请先保存并生成匹配的视频。"); return; } setBusy("adopt"); setError("");
    try { const latest = (await replicaApi.job(job.id)).job; const result = await replicaApi.select(job.id, latest.version, batch.id); setJob(result.job); setNotice("这版视频已选用，可以继续剪辑或制作标题封面。"); }
    catch (e) { fail(e); } finally { if (alive.current) setBusy(""); }
  }
  async function continueWith(mode: "edit" | "cover") {
    if (!job || busy) return; if (dirty) { setError("当前修改尚未生成视频，请先保存并制作。"); return; } setBusy("continue"); setError("");
    try { const result = await replicaApi.materials(job.id, job.version); if (alive.current) (mode === "edit" ? onEditVideo : onPrepareVideo)(result.job.id); }
    catch (e) { fail(e); } finally { if (alive.current) setBusy(""); }
  }
  const fields = selected?.model?.parameterSchema?.properties || {};
  const advanced = Object.entries(fields).filter(([key]) => !["prompt", "duration", "durationSeconds", "seconds", "personCount"].includes(key));
  const imageLimit = ["viral_max","viral_story","image_reference", "multiref_extended", "multiref_creation"].includes(selected?.id || "") ? 9 : 6;
  const limits = { store: isWalking || selected?.id === "product_presenter" ? 1 : imageLimit, products: selected?.id === "product_presenter" ? 1 : imageLimit, target: 1, people: selected?.id === "person_swap" || isViral ? 2 : 1, narration: 1, audio: 3, videos: selected?.id === "multimodal_creation" ? 1 : selected?.id === "multiref_creation" ? 3 : 2, images: imageLimit };
  const scriptScope=(draft.value.writingKey||job?.id||scenario)+(isViral?":"+form.recipe:"");
  const selectedBatch = state?.history.find(b => b.id === job?.replica.selected_batch_id);
  const dirty = !!job && stableSignature(draft.value.form) !== stableSignature(job.replica.draft);
  return <ReadFreshnessBoundary stale={reads.failed}><div className="replica-workspace" data-scenario={scenario}>
    <header className="page-heading"><div><h1>{title(scenario)}</h1><p className="muted">{sceneDescriptions[scenario]}</p></div><div className="replica-actions">{onBack && <button className="secondary" type="button" onClick={onBack}>返回标准口播</button>}<button className="secondary" disabled={!!busy || sourceBusy || narrationBusy} onClick={() => void newTask()}>开始新任务</button></div></header>
    <ReadFeedback value={reads} onRetry={() => void refresh().catch(fail)} />
    {error && <p className="alert error" role="alert">{error}</p>}{notice && <p className="alert notice" role="status">{notice}</p>}
    {storageBlocked && <p className="alert error">{draft.status.message}<button type="button" onClick={() => draft.reload()}>重新读取草稿</button></p>}
    {isViral&&<>
      <Routes value={form.recipe} disabled={locked||!capabilities.length} onSelect={changeRecipe}/>
      {incomingTopic&&<div className="vr-topic"><div><strong>来自获客复盘</strong><p>{incomingTopic}</p></div>
      <button className="secondary" type="button" disabled={locked} onClick={()=>{
        const facts=[form.facts,incomingTopic].filter(Boolean).join("\n");
        if(facts.length>5000){setError("加入后将超过 5000 字，请先精简业务资料。");return;}
        if(update({facts}))onDismissTopic?.();
      }}>加入业务资料</button>
      <button type="button" className="text-button" onClick={onDismissTopic}>忽略</button></div>}
    </>}
    <div className="replica-layout"><div className="replica-inputs">
      {!isViral&&<section className="replica-panel"><h2>制作方式</h2><RecipeOptions recipes={recipes} scenario={scenario} current={selected?.id} disabled={locked} onChoose={changeRecipe} />{selected && !selected.enabled && <p className="replica-muted">{selected.unavailable_reason}</p>}</section>}
      {isWalking && <WalkingPromptEditor value={draft.value.form.instructions} defaultPrompt={selected?.default_instructions || ""} disabled={locked} onChange={instructions => update({ instructions })} />}
      {!hideSource && <section className={"replica-panel"+(isViral&&draft.value.referenceId?" vr-source-ready":"")}><h2>{scenario === "dance" ? "动作参考视频" : "参考视频"}{selected?.reference === false && <small>可不提供</small>}</h2><label>从素材库选择<select value={draft.value.referenceId} disabled={locked || !!job || !!draft.value.jobId} onChange={e=>chooseReference(e.target.value,assets.find(a=>a.id===e.target.value)?.name||"")}><option value="">选择参考视频</option>{assets.filter(a => ["avatar", "reference_video"].includes(a.kind)).map(a => <option key={a.id} value={a.id}>{a.name}</option>)}</select></label>
        <ReplicaSource allowTranscript={scenario !== "dance"} userId={userId} scenario={scenario} active={active} disabled={!!busy || !!running || storageBlocked || !!draft.value.pendingQuote || !!draft.value.pendingBatch || (isViral && (uncertain || !!draft.value.creation || sourceBusy))} jobId={draft.value.jobId} referenceId={draft.value.referenceId} onPrepareJob={async () => (await persist()).id} onBusy={setSourceBusy} onError={fail} onAsset={(id,name)=>{chooseReference(id,name);if(isViral)void loadAssets().catch(fail)}} onTranscript={text => { if (current.current.original !== text) draft.update(p => ({ ...p, original: text })); }} />
        {!isViral&&<>
        {draft.value.referenceId && <MediaPreview controls preload="metadata" src={`/api/media/assets/${encodeURIComponent(draft.value.referenceId)}/file`} aria-label="本次参考视频" />}
        <div className="replica-two">{selected?.reference !== false && <label>片段起点（秒）<input type="number" min="0" step="0.1" value={draft.value.form.start_seconds} disabled={locked} onChange={e => update({ start_seconds: Number(e.target.value) })} /></label>}<label>制作时长（秒）<input type="number" min="1" max={selected?.max_seconds || 60} step="1" value={draft.value.form.duration_seconds} disabled={locked} onChange={e => update({ duration_seconds: Number(e.target.value) })} /></label></div><p className="replica-muted">{selected ? `当前方式最多${selected.max_seconds}秒，实际以可用设置为准。` : "正在读取制作方式…"}请选择实际片段；不会自动截断原视频。</p></>}
      </section>}
      {isViral&&<>
        <ViralDirector key={scriptScope+":"+(reference?.id??"")} reference={hideSource?undefined:reference} form={form} disabled={locked} onChange={update}
          analysis={<>
        <div className="vr-facts"><h2>要解决谁的什么问题？</h2>
          <textarea aria-label="业务资料" rows={3} maxLength={5000} disabled={locked} value={form.facts} placeholder="例如：本地门店想回应客人对周末预约、服务范围和价格的疑问。只填写可核实的信息。" onChange={e=>update({facts:e.target.value})}/>
        </div>
        <Analyze form={form} disabled={locked} onChange={update} reference={reference} active={active} transcript={draft.value.original} onBusy={setSourceBusy} onError={fail}/></>}/>
      </>}
      <section className="replica-panel"><h2>{isWalking ? "选择背景、人物与配音" : scenario === "dance" ? "选择人物形象" : scenario === "omni_reference" ? "添加参考素材" : selected?.id === "motion_replica" ? "自己的目标展示图" : "换成自己的素材"}</h2>{selected?.id === "motion_replica" && <p className="replica-muted">此方式使用一张目标图参考动作。分别上传场景、人物和商品，请选择参考重制或商品讲解。</p>}
        {selected?.id === "background_edit" && <p className="replica-muted">此方式按文字修改背景；需要使用自己的门店照片时，请选择参考重制。</p>}
        {isViral?<><p className="replica-muted">人物、服装和商品各自选图。要展示的商品与要穿的服装可以用同一张图，请分别添加。标记用于引导模型，不保证逐帧一致。</p>
        <ReplicaAssets onlyPhotos labels={{people:"人物照片",images:"服装图",products:"商品图",store:"场景图",audio:"参考音频"}} active={active}
          roles={selected?.roles??[]} value={form.roles} assets={assets} disabled={locked} limits={limits} onChange={roles=>update({roles})} onImported={loadAssets} onError={fail} onBusy={setSourceBusy}/>
        </>:selected?.roles.length ? <><ReplicaAssets active={active} roles={selected.roles.filter(role => !["images", "audio", "videos", ...(isWalking ? ["narration"] : [])].includes(role))} value={draft.value.form.roles} assets={assets} disabled={locked} limits={limits} onChange={roles => update({ roles })} onImported={loadAssets} onError={fail} onBusy={setSourceBusy} />{selected.roles.some(role => ["images", "audio", "videos"].includes(role)) && <details className="replica-optional"><summary>补充参考素材</summary><ReplicaAssets active={active} roles={selected.roles.filter(role => ["images", "audio", "videos"].includes(role))} value={draft.value.form.roles} assets={assets} disabled={locked} limits={limits} onChange={roles => update({ roles })} onImported={loadAssets} onError={fail} onBusy={setSourceBusy} /></details>}</> : null}
        {isWalking && <button type="button" className="text-button" disabled={locked} onClick={() => void loadAssets().catch(fail)}>刷新配音与素材</button>}
        {scenario === "omni_reference" && <label>制作时长（秒）<input aria-label="制作时长（秒）" type="number" min="1" max={selected?.max_seconds || 60} step="1" value={draft.value.form.duration_seconds} disabled={locked} onChange={e => update({ duration_seconds: Number(e.target.value) })} /></label>}
      </section>
      {isWalking && <WalkingNarrationPanel key={draft.value.writingKey || job?.id || "new"} userId={userId} scope={draft.value.writingKey || job?.id || "new"}
        active={active} disabled={videoLocked} selectedId={draft.value.form.roles.narration[0] || ""} onBusy={setNarrationBusy} onReady={setNarrationIsReady} onAuthError={onAuthError}
        onUse={async asset => { await loadAssets(); if (!alive.current || !draft.update(value => ({ ...value, form: { ...value.form, roles: { ...value.form.roles, narration: [asset.id] } } }))) throw new Error("配音已保存，当前制作草稿未能更新，请重新读取后选择。"); }}>
        <ReplicaAssets active={active} roles={["narration"]} value={draft.value.form.roles} assets={assets} disabled={locked} limits={limits}
          onChange={roles => update({ roles })} onImported={loadAssets} onError={fail} onBusy={setSourceBusy} />
      </WalkingNarrationPanel>}
      {!isWalking && <section className="replica-panel"><h2>文案与画面要求</h2>{selected?.script ? <>{!isViral&&<label>门店或商品资料<textarea aria-label="门店或商品资料" rows={3} value={draft.value.form.facts} disabled={locked} placeholder="名称、主推项目、卖点、地点或优惠；按需填写。" onChange={e => update({ facts: e.target.value })} /></label>}<ReplicaScript key={scriptScope} userId={userId} scope={scriptScope} active={active} disabled={locked} value={draft.value.form.script} facts={draft.value.form.facts} original={isViral&&hideSource?"":draft.value.original} onChange={script => update({ script })} onError={fail} /></> : <p className="replica-muted">{scenario === "dance" ? "人物跟随参考片段的动作；配乐可在生成后继续剪辑时调整。" : "当前方式修改画面。需要换台词时，选择参考重制或商品讲解。"}</p>}
        {(fields.prompt||isViral) && <label>画面要求<textarea aria-label="画面要求" rows={4} value={draft.value.form.instructions} disabled={locked} placeholder="描述要保留和修改的内容、人物动作与镜头要求。" onChange={e => update({ instructions: e.target.value })} /></label>}
        {(selected?.sound.length || 0) > 1 && <label>声音处理<select value={draft.value.form.sound} disabled={locked} onChange={e => update({ sound: e.target.value as ReplicaDraft["sound"] })}>{selected?.sound.map(sound => <option value={sound} key={sound}>{sound === "original" ? "保留原片声音" : sound === "silent" ? "静音" : "使用生成视频的声音"}</option>)}</select></label>}
        {selected?.id === "product_presenter" && <p className="replica-muted">商品讲解不支持指定配音；使用自己的录音可在后续剪辑中添加。</p>}
        {selected?.roles.includes("audio") && <p className="replica-muted">参考音频引导声音，不保证逐字念稿或口型一致。{onVoiceManagement && <button type="button" className="text-button" onClick={onVoiceManagement}>前往声音管理准备配音</button>}</p>}
      </section>}
      <details className="replica-panel"><summary>高级设置</summary><div className="replica-parameters">{advanced.map(([name, field]) => <label key={name}>{field.title || ({ aspectRatio: "画面比例", instanceType: "运行规格", megapixels: "画质", fps: "帧率", width: "宽度", height: "高度", extraFactor: "细节强度", maxSide: "最长边", targetText: "替换主体" } as Record<string, string>)[name] || name}
        {field.enum ? <select disabled={locked} value={String(draft.value.form.parameters[name] ?? field.default ?? "")} onChange={e => update({ parameters: { ...draft.value.form.parameters, [name]: field.enum!.find(v => String(v) === e.target.value)! } })}>{field.enum.map(v => <option key={String(v)} value={String(v)}>{name === "instanceType" ? ({ default: "标准", plus: "增强", ultra: "高配" } as Record<string, string>)[String(v)] || String(v) : String(v)}</option>)}</select>
          : <input disabled={locked} type={field.type === "number" || field.type === "integer" ? "number" : "text"} min={field.minimum} max={field.maximum} step={field.type === "number" ? "any" : 1} value={String(draft.value.form.parameters[name] ?? field.default ?? "")} onChange={e => update({ parameters: { ...draft.value.form.parameters, [name]: ["number", "integer"].includes(field.type || "") ? Number(e.target.value) : e.target.value } })} />}</label>)}</div></details>
    </div><aside className="replica-results">
      <section className="replica-panel replica-summary"><h2>本次制作</h2><strong>{selected?.name || "读取中…"}</strong><p>{hideSource ? isWalking ? "按所选配音的实际时长制作" : "使用本次选择的参考素材" : draft.value.referenceName || "尚未选择参考视频"}</p>{job && <TaskNumber label="任务编号" value={job.business_number || job.id} />}{isViral?<><ul className="vr-check">{checks.map(([name,ok])=><li key={name} className={ok?"is-ready":""}>{ok?"✓":"○"}　{name}</li>)}</ul>
        <label className="vr-grant"><input type="checkbox" checked={form.direction?.authorized??false} disabled={locked}
          onChange={e=>update({direction:{...(form.direction??emptyDirection()), authorized:e.target.checked}})}/>我有权使用本次视频、人物、声音和图片，且已取得必要授权。</label>
        <p className="replica-muted">{selected?.enabled?"提交前请核对费用。未配置媒体服务也可在本机拆镜头、导出配方。":"可本机拆镜头、保存和导出配方。生成视频需在设置中心配置支持该方式的媒体服务。"}</p></>:<dl><div><dt>生成方式</dt><dd>使用自己的服务账号</dd></div></dl>}
        {state?.batch?.quote?.billing?.reservationMode === "initial_hold_v1" && <p className="replica-muted">实际花费暂无法准确预估，完成后按实际费用结算。</p>}
        <button className="primary" type="button" disabled={!!busy || sourceBusy || narrationBusy || isWalking && !narrationIsReady || running || uncertain || storageBlocked || !selected?.enabled || !!draft.value.pendingBatch || (isViral && !draft.value.pendingQuote && !draft.value.creation && checks.some(([,ok])=>!ok))} onClick={() => void generate()}>{busy === "generate" ? "正在准备…" : running ? "正在生成…" : uncertain || draft.value.pendingBatch ? "等待任务核对" : draft.value.pendingQuote || draft.value.creation ? "继续读取本次任务" : state?.batch?.status === "failed" ? "重新生成视频" : isViral?"核对费用并生成":"生成视频"}</button>
        {running && <p className="replica-muted" role="status">已有任务正在处理，完成或失败后可再次生成。</p>}
        {!running && uncertain && <p className="replica-muted" role="status">上次提交的结果尚未确定，请先继续查询原任务。</p>}
        {draft.value.pendingBatch && <button className="secondary" type="button" disabled={!!busy} onClick={() => void recover(draft.value.pendingBatch!)}>核对原任务</button>}
        <button className="secondary" type="button" disabled={locked || (isViral && !hideSource && !draft.value.referenceId)} onClick={() => { setBusy("save"); void persist().then(() => setNotice("制作草稿已保存。")).catch(fail).finally(() => setBusy("")); }}>保存草稿</button>
      </section>
      {isViral && <IndustryKit onUseFilters={onUseFilters} form={form} disabled={locked} onChange={update}/>}
      {isViral && <Kit key={form.recipe+"-"+draft.value.jobId} form={form} disabled={locked} onChange={update}/>}
      {job?.status === "succeeded" && <section className="replica-panel"><h2>{dirty ? "上次选用的视频" : "已选用的视频"}</h2>{dirty && <p className="replica-muted">当前修改尚未生成视频。旧版本仍可查看，继续使用前请先处理当前修改。</p>}<MediaPreview controls preload="metadata" src={`/api/remix/jobs/${job.id}/file?v=${job.version}`} aria-label="已选用视频" />{isViral&&<p className="replica-muted">无声成片交给剪辑或标题封面时，会在副本中补入等长的静音轨道。下载的原片不变。</p>}<div className="replica-actions"><button type="button" className="primary" disabled={!!busy || dirty} onClick={() => void continueWith("edit")}>继续剪辑</button><button type="button" className="secondary" disabled={!!busy || dirty} onClick={() => void continueWith("cover")}>标题封面</button></div></section>}
      {(state?.history || []).map(batch => <section className="replica-panel replica-batch" key={batch.id}><h3>{generationStateLabel(batch.status)}</h3><TaskNumber label="任务编号" value={batch.business_number || batch.id} /><p>{batch.created_at ? new Date(batch.created_at).toLocaleString() : ""}</p>{batch.shots.map(shot => <div key={shot.id}>{shot.error?.message && <p className="alert error">{shot.error.message}</p>}{shot.file_url && <>{isViral && !hideSource && !dirty && batch.plan_current?<ViralCompare reference={reference} src={shot.file_url} start={form.start_seconds} duration={form.duration_seconds}/>:<MediaPreview controls preload="metadata" src={shot.file_url} aria-label="生成视频" />}<FileDownloadLink className="secondary" fileUrl={shot.file_url}>下载视频</FileDownloadLink></>}<CloudBillingNotice billing={shot.billing} jobId={shot.job_id} /></div>)}
        {batch.status === "succeeded" && <button type="button" className="primary" disabled={!!busy || dirty || !batch.plan_current || selectedBatch?.id === batch.id} onClick={() => void adopt(batch)}>{selectedBatch?.id === batch.id ? "已选用" : "选用并保存这版"}</button>}
        {(generationRunning(batch.status) || generationUncertain(batch.status) || batch.shots.some(s => generationRunning(s.status) || generationUncertain(s.status))) && <button type="button" className="secondary" disabled={!!busy} onClick={() => void recover(batch.id)}>继续查询原任务</button>}
        {!batch.plan_current && <p className="replica-muted">制作设置已改变，这版结果仍可查看和下载。</p>}
      </section>)}
      {!state?.history.length && <section className="replica-panel replica-empty"><h2>生成结果</h2><p>选择素材和制作方式后开始制作。</p></section>}
    </aside></div>
    <section className="replica-panel"><h2>任务记录</h2><input aria-label="搜索复刻任务" placeholder="搜索任务编号或参考视频" value={search} onChange={e => setSearch(e.target.value)} /><div className="replica-history">{jobs.filter(j => `${j.reference.name} ${j.id} ${j.business_number}`.includes(search)).map(j => <button type="button" className="secondary" key={j.id} disabled={locked} onClick={() => void openJob(j)}>{j.reference.name} · {j.business_number || j.id.slice(0, 8)}</button>)}</div></section>
  </div></ReadFreshnessBoundary>;
}
