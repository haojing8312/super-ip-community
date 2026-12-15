import {useEffect,useRef,useState} from "react";
import {api,ApiError} from "./api";
import {isAuthenticationError} from "./feedback-policy";
import {platformNames,manualApi,supportsAccountAnalytics,type AnalyticsAccount} from "./manual-publishing-api";
import "./episode-reviews.css";
import {AgeChart,EpisodeOverview,type AgePoint} from "./EpisodeCharts";

export type EpisodeTarget={accountId:string;platform:AnalyticsAccount["platform"];workId:string;initialMetric?:"follower_count"|"follow_rate"};
type Moment={observation_id:string|null;value:number|null;status:string;cutoff:string|null;observed:string|null;metrics:Record<string,number|null>|null};
type Sample=Moment & {work_id:string;title:string;published_at:string};
type Report={work_followers_available?:boolean;production_method?:string;cover_url?:string|null;creation_id?:string|null;time_source?:string;platform_displayed_at?:string|null;source?:{title:string;benchmarks:{title:string}[]}|null;nodes?:AgePoint[];id?:string;fingerprint:string;work_id:string;title:string;platform:string;series:string;published_at:string|null;version:number;content_id:string|null;hours:number;metric:string;current:Moment;baseline:number|null;coverage:number;samples:Sample[]};
type Work={work_id:string;title:string;content_id?:string;published_at:string|null;display:Record<string,string|null>;cover_url:string|null;observed_at:string;series?:string;series_version?:number};
type WorkPage={items:Work[];count:number;matched_count:number};
type Experiment={id:string;work_id:string;platform:string;hours:number;metric:string;series:string;report_id:string;original_title:string;base:number;creation_id:string;experiment:{title:string;change:string;keep:string;improvement:number};version:number;followup:string|null;actual:(Moment&{title:string})|null;verdict:{original_method?:string;sequel_method?:string;delta:number;met:boolean;confirmed_at:string;actual:Moment}|null};
type Failure=(err:unknown)=>void;
const base="/content-center";
const platformName=(p:string)=>platformNames[p] || p;
const metrics=(p:string):Record<string,string>=>({follower_count:"作品新增关注",follow_rate:"每千次"+(p==="xhs"?"浏览":"播放")+"带来的关注",save_rate:"每千次"+(p==="xhs"?"浏览":"播放")+"收藏",play_count:p==="xhs"?"浏览":"播放",collect_count:"收藏",like_count:"点赞",comment_count:"评论",share_count:"分享"});
const numeric=(n:number|null|undefined)=>n==null?"—":n.toLocaleString("zh-CN",{maximumFractionDigits:2});
const when=(v:string|null)=>v?new Date(v).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit"}):"待补充";
const write=(value:unknown,method="POST")=>({method,body:JSON.stringify(value)});
const path=(t:EpisodeTarget)=>base+"/account-analytics/"+t.platform+"/"+encodeURIComponent(t.accountId);
const workPath=(t:EpisodeTarget)=>path(t)+"/works/"+encodeURIComponent(t.workId);
function useQuery<T>(url:string|null,revision:number,fail:Failure){
  const [data,save]=useState<{url:string;revision:number;value:T}|null>(null);
  const failure=useRef(fail);failure.current=fail;
  useEffect(()=>{if(!url)return;const abort=new AbortController();
    void api<T>(url,{signal:abort.signal}).then(value=>{if(!abort.signal.aborted)save({url,revision,value});})
      .catch(e=>{if(!abort.signal.aborted)failure.current(e);});
    return ()=>abort.abort();
  },[url,revision]);
  return data?.url===url && data?.revision===revision?data.value:null;
}

function Evidence({report:r}:{report:Report}){
  const m=metrics(r.platform)[r.metric];
  return <><div className="er-numbers"><div><small>本期 · {m}</small><strong>{numeric(r.current.value)}</strong></div><div><small>同系列中位数</small><strong>{numeric(r.baseline)}</strong></div><div><small>有效样本 / 候选</small><strong>{r.coverage} / {r.samples.length}</strong></div></div>
  <p className="er-muted">发布于 {when(r.published_at)} · {r.time_source} · 节点截止 {when(r.current.cutoff)} · {r.current.observed?"本期观测 "+when(r.current.observed)+" · "+r.current.status:r.current.status}</p>
  {r.current.metrics&&<p className="er-muted">本期观测　{metrics(r.platform).play_count} {numeric(r.current.metrics.play_count)}　{r.metric==="follow_rate"||r.metric==="follower_count"?"作品新增关注":"收藏"} {numeric(r.current.metrics[r.metric==="follow_rate"||r.metric==="follower_count"?"follower_count":"collect_count"])}</p>}
  <details><summary>查看可比作品与排除原因</summary>{r.samples.length?<div className="er-scroll"><table><thead><tr><th>同系列作品</th><th>观测时间</th><th>{m}</th><th>状态</th></tr></thead><tbody>{r.samples.map(s=><tr key={s.work_id}><td>{s.title}</td><td>{s.observed?when(s.observed):"—"}</td><td>{numeric(s.value)}</td><td>{s.status}</td></tr>)}</tbody></table></div>:<p>将该账号更早发布的同类作品归入同一系列，即可建立对照。</p>}</details></>;
}

function Suggestion({r,saveReport,onOpenCreation,fail}:{r:Report;saveReport:()=>Promise<Report>;onOpenCreation:(id:string)=>void;fail:Failure}){
  const name=metrics(r.platform)[r.metric];
  const [editing,setEditing]=useState(false);
  const canAdopt=r.current.value!=null && r.baseline!=null;
  const [title,setTitle]=useState("延伸选题 · "+r.title.slice(0,80));
  const [change,setChange]=useState(r.metric==="follow_rate"||r.metric==="follower_count"?"只改开头，先点明这条内容适合哪类观众。":r.metric==="play_count"?"只改开头，用一个具体问题引出同一主题。":"只改讲解结构，用一次逐步演示讲清同一主题。");
  const [keep,setKeep]=useState("保持同一账号、系列和制作方式"),[goal,setGoal]=useState("2"),[busy,setBusy]=useState(false);
  const mounted=useRef(true);useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  async function perform(fn:()=>Promise<void>){if(busy)return;setBusy(true);try{await fn();}catch(e){if(mounted.current)fail(e);}finally{if(mounted.current)setBusy(false);}}
  if(r.creation_id)return <section className="er-card er-proposal"><h2>已加入下一轮选题</h2><p>可以继续原稿，或到续集验证查看本次目标。</p><button className="primary" onClick={()=>onOpenCreation(r.creation_id!)}>打开已采用的选题</button></section>;
  return (<section className="er-card er-proposal"><h2>下一期建议</h2>{canAdopt?<><p>本期{name}为 {numeric(r.current.value)}，同系列中位数为 {numeric(r.baseline)}。{r.current.value!>=r.baseline!?"可围绕同一主题设计续集，检验换一种讲法后表现能否延续。":"可保留主题，选择一个具体环节验证改进。"}</p>
  {!editing?<><p className="er-next">{change}</p><button className="primary" onClick={()=>setEditing(true)}>编辑并加入选题</button></>:<><label>选题标题<input value={title} onChange={e=>setTitle(e.target.value)} maxLength={300}/></label>
  <label>下一条只改什么<textarea value={change} onChange={e=>setChange(e.target.value)} placeholder="例如：把概念说明改为逐步实操" maxLength={2000}/></label>
  <label>保持条件<input value={keep} onChange={e=>setKeep(e.target.value)} maxLength={2000}/></label>
  <label>{name}至少增加<input type="number" min="0.01" step="any" value={goal} onChange={e=>setGoal(e.target.value)}/></label>
  <button className="primary" disabled={busy||!title.trim()||!change.trim()||!keep.trim()||!(Number(goal)>0)} onClick={()=>void perform(async()=>{
    const frozen=await saveReport();const result=await api<{creation_id:string}>(base+"/episode-reviews/"+frozen.id+"/actions",write({title:title.trim(),change:change.trim(),keep:keep.trim(),improvement:Number(goal)}));
    if(mounted.current)onOpenCreation(result.creation_id);
  })}>加入选题并打开稿件</button></>}</>:<p>{r.current.value==null?r.current.status+"。":"本期已有观测。"}需要本期精确值及至少 3 条合格的同系列样本才能生成比较建议。</p>}</section>);
}

function ReviewCard({target,item,changed,onOpenCreation,fail,rev}:{target:EpisodeTarget;item:Work|null;changed:()=>void;onOpenCreation:(id:string)=>void;fail:Failure;rev:number}){
  const [hours,setHours]=useState(72),[metric,setMetric]=useState<string>(target.initialMetric||"save_rate");
  const [method,setMethod]=useState("未知");
  const [series,setSeries]=useState(""),[published,setPublished]=useState(""),[contentSearch,searchContent]=useState(""),[picked,pick]=useState<string|null>(null);
  const [busy,setBusy]=useState(false),[notice,notify]=useState("");
  const mounted=useRef(true);useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
  const url=workPath(target);
  const r=useQuery<Report>(url+"/review?hours="+hours+"&metric="+metric,rev,fail);
  const candidate=useQuery<{items:{id:string;title:string}[]}>(contentSearch.trim()?base+"/items?q="+encodeURIComponent(contentSearch.trim())+"&limit=15":null,rev,fail);
  useEffect(()=>{if(r){setSeries(r.series);setMethod(r.production_method||"未知");}},[r?.work_id,r?.version]);
  useEffect(()=>notify(""),[hours,metric]);


  async function perform(fn:()=>Promise<void>){if(busy)return;setBusy(true);try{await fn();}catch(e){if(mounted.current)fail(e);}finally{if(mounted.current)setBusy(false);}}
  function freeze(){
    return api<Report>(url+"/review",write({hours,metric,fingerprint:r!.fingerprint}));
  }
  if(!r)return <p role="status">正在读取作品观测…</p>;
  return <><div className="er-identity">{(r.cover_url||item?.cover_url)&&<img alt="" src={r.cover_url||item?.cover_url||""} referrerPolicy="no-referrer"/>}<div><span className="er-muted">{platformName(target.platform)} · {r.series||"待归类"}</span><h2>{r.title}</h2><small>{item?.content_id||r.content_id?"已关联本地内容":"平台作品 · 可直接复盘"}</small></div></div>
  {r.source&&<details><summary>原稿与对标依据</summary><p>{r.source.title}</p>{r.source.benchmarks.map((b,i)=><p key={i}>{b.title}</p>)}</details>}
  <EpisodeOverview target={target} revision={rev}/>
  <details className="er-card" open={!r.series||!r.published_at?true:undefined}><summary>作品系列与来源</summary>
    <div className="er-tools"><label>系列名称<input value={series} maxLength={100} placeholder="例如：工业识图" onChange={e=>setSeries(e.target.value)}/></label>
    {r.time_source!=="平台发布时间"&&<label>核对实际发布时间（本地时间）{r.platform_displayed_at&&<small>平台列表：{when(r.platform_displayed_at)}</small>}<input type="datetime-local" value={published} onChange={e=>setPublished(e.target.value)}/></label>}
    <label>制作方式<select value={method} onChange={e=>setMethod(e.target.value)}>{["未知","真人录制","数字人制作"].map(m=><option key={m}>{m}</option>)}</select></label><button className="secondary" disabled={busy} onClick={()=>void perform(async()=>{
      await api(url+"/series",write({series,expected_version:r.version,production_method:method,...(published?{published_at:new Date(published).toISOString()}:{}),...(picked!==null?{content_id:picked}:{})},"PATCH"));
      if(mounted.current){setPublished("");pick(null);searchContent("");changed();notify("作品归类已保存");}
    })}>保存归类</button></div>
    <details><summary>关联内容档案（选填）</summary><input aria-label="查找本地内容" value={contentSearch} placeholder="输入本地内容标题" onChange={e=>searchContent(e.target.value)}/>{candidate&&<select aria-label="选择本地内容" value={picked??r.content_id??""} onChange={e=>pick(e.target.value)}><option value="">选择内容档案</option>{candidate.items.map(c=><option key={c.id} value={c.id}>{c.title}</option>)}</select>}{r.content_id&&<button onClick={()=>pick("")}>解除手工关联</button>}</details></details>
  <section className="er-node-table"><div className="er-line"><h2>同龄比较</h2><select aria-label="比较指标" value={metric} onChange={e=>setMetric(e.target.value)}>{Object.entries(metrics(target.platform)).filter(([k])=>!["follow_rate","follower_count"].includes(k)||r.work_followers_available||metric===k).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></div>
    <div className="er-scroll"><table><thead><tr><th>复盘节点</th><th>本期{metrics(target.platform)[metric]}</th><th>同系列中位数</th><th>有效样本</th><th>观测状态</th></tr></thead>
    <tbody>{r.nodes?.map(n=><tr key={n.hours} data-selected={n.hours===hours}><td><button aria-pressed={n.hours===hours} onClick={()=>setHours(n.hours)}>第 {n.hours/24} 天</button></td><td>{numeric(n.current.value)}</td><td>{numeric(n.baseline)}</td><td>{n.coverage} 条</td><td>{n.current.status}</td></tr>)}</tbody></table></div></section>
  <div className="er-columns"><section className="er-card"><h2>同期表现</h2><Evidence report={r}/>{r.nodes&&<AgeChart nodes={r.nodes}/>}<div className="er-tools"><button disabled={busy} onClick={()=>void perform(async()=>{await freeze();if(mounted.current){notify("复盘与观测依据已保存");changed();}})}>保存本次复盘</button></div></section>
  <Suggestion key={r.fingerprint} r={r} saveReport={freeze} onOpenCreation={onOpenCreation} fail={fail}/></div>
  {notice&&<p role="status">{notice}</p>}</>;
}

function WorkPicker({account,value,onSelect,rev,fail,regroup}:{account:AnalyticsAccount;value:string;onSelect:(v:string,w?:Work)=>void;rev:number;fail:Failure;regroup?:()=>void}){
  const [selected,mark]=useState<Record<string,number>>({}),[series,setSeries]=useState(""),[saving,setSaving]=useState(false);
  const [search,setSearch]=useState(""),[q,setQ]=useState(""),[offset,setOffset]=useState(0);
  useEffect(()=>{const tm=setTimeout(()=>{setQ(search.trim());setOffset(0);},200);return()=>clearTimeout(tm);},[search]);
  const page=useQuery<WorkPage>(base+"/account-analytics/"+account.platform+"/"+encodeURIComponent(account.id)+"?days=7&offset="+offset+"&q="+encodeURIComponent(q),rev,fail);
  return <div className="er-tools"><input aria-label="按标题查作品" placeholder="按标题查作品" value={search} onChange={e=>setSearch(e.target.value)}/>
    <select aria-label="选择平台作品" value={value} onChange={e=>onSelect(e.target.value,page?.items.find(i=>i.work_id===e.target.value))}><option value="">选择平台作品</option>{value&&!page?.items.some(w=>w.work_id===value)&&<option value={value}>已选择的作品</option>}
      {page?.items.map(w=><option key={w.work_id} value={w.work_id}>{w.title} · {when(w.published_at)}</option>)}</select>
    {page&&page.matched_count>50&&<><button disabled={!offset} onClick={()=>setOffset(v=>Math.max(0,v-50))}>上一页</button><button disabled={offset+50>=page.matched_count} onClick={()=>setOffset(v=>v+50)}>下一页</button></>}
    {page?.count===0&&<span className="er-muted">这个账号尚无已同步作品</span>}
    {regroup&&page&&page.count>0&&<details className="er-group"><summary>批量归入同一系列</summary><p className="er-muted">勾选同一题材的作品。可用上方搜索缩小列表，单次最多选择 50 条。</p>
      <div className="er-group-list">{page.items.map(w=><label key={w.work_id}><input type="checkbox" checked={w.work_id in selected} disabled={saving||(!(w.work_id in selected)&&Object.keys(selected).length>=50)} onChange={e=>{const next={...selected};if(e.target.checked)next[w.work_id]=w.series_version||0;else delete next[w.work_id];mark(next);}}/>{w.title}{w.series&&<small> · {w.series}</small>}</label>)}</div>
      <div className="er-tools"><input aria-label="批量归类系列" value={series} maxLength={100} placeholder="系列名称" onChange={e=>setSeries(e.target.value)}/><button disabled={saving||!series.trim()||!Object.keys(selected).length} onClick={async()=>{
        setSaving(true);try{await api(base+"/account-analytics/"+account.platform+"/"+encodeURIComponent(account.id)+"/series",write({series:series.trim(),versions:selected},"PATCH"));mark({});regroup();}catch(e){fail(e);}finally{setSaving(false);}
      }}>归类所选 {Object.keys(selected).length} 条</button></div></details>}
    </div>
}
function Experiments({items,account,rev,fail,reload,open,show,nextReview}:{nextReview:(id:string)=>void;items:Experiment[];account:AnalyticsAccount|undefined;rev:number;fail:Failure;reload:()=>void;open:(s:string)=>void;show:(s:string)=>void}){
  const [mode,setMode]=useState("未知");
  const [chosen,setChosen]=useState<Record<string,string>>({}),[expanded,setExpanded]=useState("");
  const [busy,setBusy]=useState(false);
  const perform=async(fn:()=>Promise<unknown>)=>{setBusy(true);try{await fn();reload();}catch(e){fail(e);}finally{setBusy(false);}};
  return <>{items.length===0&&<p>采用作品复盘中的建议后，可以在这里打开稿件和验证续集表现。</p>}
    {items.map(e=>{const metric=metrics(e.platform)[e.metric], actual=e.verdict?.actual??e.actual;
    return <section key={e.id} className="er-card"><div className="er-line"><h2>{e.experiment.title}</h2><button onClick={()=>open(e.creation_id)}>打开稿件</button></div>
    <p>{e.experiment.change}</p><p className="er-muted">保持条件 · {e.experiment.keep}</p><p>{platformName(e.platform)} · 原作「{e.original_title}」 · 第 {e.hours/24} 天，{metric}至少增加 {numeric(e.experiment.improvement)}</p>
    <button onClick={()=>show(e.report_id)}>查看原复盘依据</button>
    {e.followup&&<><p>续集 · {e.actual?.title}</p><div className="er-numbers"><div><small>原作</small><strong>{numeric(e.base)}</strong></div><div><small>续集</small><strong>{numeric(actual?.value)}</strong></div><div><small>变化</small><strong>{numeric(actual?.value!=null?actual.value-e.base:null)}</strong></div></div></>}
    {e.verdict?<p role="status">{e.verdict.met?"已达到预设目标":"尚未达到预设目标"} · {when(e.verdict.confirmed_at)} 保存。{e.verdict.original_method!=="未知"&&e.verdict.sequel_method!=="未知"&&e.verdict.original_method!==e.verdict.sequel_method?"两期制作方式也发生了变化。":""}单次对比还会受到制作和分发差异影响。 {e.followup&&<button onClick={()=>nextReview(e.followup!)}>复盘这条续集</button>}</p>:
    <>{e.followup&&<p>{actual?.status} {actual?.observed?when(actual.observed):""} <button disabled={busy||actual?.value==null} onClick={()=>void perform(()=>api(base+"/episode-experiments/"+e.id+"/confirm?version="+e.version+"&observation_id="+encodeURIComponent(actual?.observation_id||""),write({})))}>保存验证结果</button></p>}
    <div><button aria-expanded={expanded===e.id} onClick={()=>setExpanded(expanded===e.id?"":e.id)}>{e.followup?"更换续集关联":"关联已发布续集"}</button>{expanded===e.id && (account?.platform===e.platform?<><p className="er-muted">选择确认属于本次选题的续集。未归类的作品将沿用原作系列。</p><WorkPicker account={account} value={chosen[e.id]||""} onSelect={v=>setChosen(prev=>({...prev,[e.id]:v}))} rev={rev} fail={fail}/><label>续集制作方式<select value={mode} onChange={ev=>setMode(ev.target.value)}>{["未知","真人录制","数字人制作"].map(m=><option key={m}>{m}</option>)}</select></label> <button disabled={busy||!chosen[e.id]} onClick={()=>void perform(()=>api(path({accountId:account.id,platform:account.platform,workId:""})+"/experiments/"+e.id+"/followup",write({work_id:chosen[e.id],expected_version:e.version,production_method:mode},"PUT")))}>确认关联</button></>:<p>请在上方选择原作所在的发布账号。</p>)}</div></>}</section>;})}</>;
}
export default function EpisodeReviews({initial,onOpenCreation,onAuthError,onPeriod}:{onPeriod:()=>void;initial:EpisodeTarget|null;onOpenCreation:(id:string)=>void;onAuthError:Failure}){
  const [accounts,setAccounts]=useState<AnalyticsAccount[]>([]),[accountId,setId]=useState(initial?.accountId||""),[workId,setWork]=useState(initial?.workId||""),[item,setItem]=useState<Work|null>(null);
  const [view,setView]=useState<"current"|"history"|"verify">("current"),[rid,setRid]=useState(""),[revision,refresh]=useState(0),[error,setError]=useState("");
  const reload=()=>{setError("");refresh(n=>n+1);};
  const fail=(e:unknown)=>{if(e instanceof ApiError&&isAuthenticationError(e))onAuthError(e);else setError(e instanceof Error?e.message:"暂时无法读取复盘");};
  useEffect(()=>{const abort=new AbortController();void manualApi.accounts(abort.signal).then(r=>{if(!abort.signal.aborted){const supported=r.items.filter(supportsAccountAnalytics);setAccounts(supported);setId(v=>v||supported[0]?.id||"");}}).catch(e=>{if(!abort.signal.aborted)fail(e);});return()=>abort.abort();},[revision]);
  const account=accounts.find(a=>a.id===accountId);
  const saved=useQuery<{items:{id:string;title:string;hours:number;metric:string;platform:string;created_at:string}[]}>(view==="history"?base+"/episode-reviews":null,revision,fail);
  const report=useQuery<Report>(view==="history"&&rid?base+"/episode-reviews/"+rid:null,revision,fail);
  const exps=useQuery<{items:Experiment[]}>(view==="verify"&&account?path({accountId:account.id,platform:account.platform,workId:""})+"/experiments":null,revision,fail);
  return <section className="er-workspace"><div className="er-tools">{([["current","单期复盘"],["history","已存复盘"],["verify","续集验证"]] as const).map(([key,name])=><button key={key} aria-pressed={view===key} onClick={()=>{setError("");setView(key);}}>{name}</button>)}<button onClick={onPeriod}>周／月复盘</button></div>
    {error&&<p role="alert">{error} <button onClick={reload}>刷新</button></p>}
    <div className="er-selector">{view!=="history"&&<label>发布账号　<select value={accountId} onChange={e=>{setId(e.target.value);setWork("");setItem(null);setError("");}}><option value="">选择账号</option>{accounts.map(a=><option value={a.id} key={a.id}>{platformName(a.platform)} · {a.nickname}</option>)}</select></label>}
    {view==="current"&&account&&<WorkPicker key={account.id} regroup={reload} account={account} value={workId} onSelect={(id,w)=>{setWork(id);setItem(w??null);setError("");}} fail={fail} rev={revision}/>}
    </div>
    {view==="current"&&account&&<>{workId?<ReviewCard key={account.id+":"+workId} target={{accountId,platform:account.platform,workId,initialMetric:initial?.workId===workId&&initial.accountId===accountId?initial.initialMetric:undefined}} item={item} changed={reload} rev={revision} fail={fail} onOpenCreation={onOpenCreation}/>:<p>选择一条已同步作品，查看发布后第 1、3、7 天的表现。</p>}</>}
    {view==="current"&&!account&&<p>请先在「多渠道发布 → 平台账号」选择发布账号，并在账号分析同步作品。</p>}
    {view==="history"&&<><label>已保存的复盘　<select value={rid} onChange={e=>setRid(e.target.value)}><option value="">选择记录</option>{saved?.items.map(r=><option key={r.id} value={r.id}>{r.title} · 第 {r.hours/24} 天 · {metrics(r.platform)[r.metric]} · {when(r.created_at)}</option>)}</select></label>{report&&<div className="er-card"><h2>{report.title} · 第 {report.hours/24} 天</h2><Evidence report={report}/><Suggestion key={rid} r={report} saveReport={async()=>report} onOpenCreation={onOpenCreation} fail={fail}/></div>}</>}
    {view==="verify"&&exps&&<Experiments key={accountId} items={exps.items} nextReview={id=>{setWork(id);setItem(null);setView("current");}} account={account} fail={fail} rev={revision} reload={reload} open={onOpenCreation} show={id=>{setRid(id);setView("history");}}/>}
  </section>;
}


export function FrozenReviewForDraft({id,fail}:{id:string;fail:Failure}){
  const [opened,setOpened]=useState(false);
  const r=useQuery<Report>(opened?base+"/episode-reviews/"+encodeURIComponent(id):null,0,fail);
  return <section className="er-workspace"><details onToggle={e=>setOpened(e.currentTarget.open)}><summary>查看原作复盘依据</summary>
    {opened&&(r?<div className="er-card"><h2>{r.title} · 第 {r.hours/24} 天</h2><Evidence report={r}/></div>:<p>正在读取保存的依据…</p>)}
  </details></section>;
}
