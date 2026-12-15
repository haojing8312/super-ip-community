import { useEffect, useId, useRef, useState, type ReactNode, type Dispatch, type SetStateAction } from "react";
import { api, ApiError } from "./api";
import { isAuthenticationError } from "./feedback-policy";
import { manualApi, supportsAccountAnalytics, type AnalyticsAccount as Account } from "./manual-publishing-api";
import type {EpisodeTarget} from "./EpisodeReviews";
import {EpisodeOverview} from "./EpisodeCharts";
import AccountFollowerTrend, {type FollowersTrend} from "./AccountFollowerTrend";
import "./account-analytics.css";

const douyinLabels = {
  play_count: "播放", like_count: "点赞", comment_count: "评论", collect_count: "收藏", share_count: "分享",
} as const;
const platforms = {
  bilibili: {name:"B站", work:"稿件", labels:douyinLabels},
  wxSph: {name:"视频号", work:"视频", labels:douyinLabels},
  kuaishou: {name:"快手", work:"作品", labels:douyinLabels},
  douyin: {name:"抖音", work:"作品", labels:douyinLabels},
  xhs: {name:"小红书", work:"笔记", labels:{...douyinLabels, play_count:"浏览"}},
} as const;
type PlatformCopy = typeof platforms[Account["platform"]];
type Metric = keyof typeof douyinLabels;
const metrics = Object.keys(douyinLabels) as Metric[];
const trendMetrics: Metric[] = ["play_count", "like_count", "collect_count", "share_count"];
type Display = Partial<Record<Metric|"follower_count"|"coin_count"|"danmaku_count", string | null>>;
type Values = Partial<Record<Metric, number | null>>;
type Work = {
  work_id: string; content_id?: string; title: string; published_at: string | null; status: string | null;
  cover_url?: string | null; display: Display; metrics?: Values & {follower_count?:number|null}; observed_at: string;
};
type TrendPoint = { date: string; metrics: Values; coverage: Values };
type Trend = { start: string; end: string; timezone: string; points: TrendPoint[] };
type Identity = {display_name:string|null; avatar_url:string|null};
type Summary = {
  followers?: FollowersTrend;
  tracking?: {enabled:boolean;notice?:string;missed?:number;next_node?:string|null;retry_after?:string|null};
  account?: Identity;
  run: { state: string; n: number; total: number | null; message: string; updated: string } | null;
  items: Work[]; count: number; matched_count: number; rankings: Partial<Record<Metric, Work[]>>; trend: Trend;
};
type RecordPoint = {source?:string; observed_at: string; display: Display};
type Feedback = (error: unknown) => void;
const post = (value: object) => ({method: "POST", body: JSON.stringify(value)});
const fmtNumber = (value: number) => value.toLocaleString("zh-CN");
const stamp = (value: string | null, time = true) => value ? new Date(value).toLocaleString("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit", ...(time ? {hour: "2-digit", minute: "2-digit"} : {}),
}) : "—";
const rendered = (data: Display, key: Metric) => {
  const value = data[key];
  if (!value || /^[-—–]$/.test(value)) return "—";
  const normalized = value.replaceAll(",", "");
  return /^\d+$/.test(normalized) && Number.isSafeInteger(Number(normalized)) ? fmtNumber(Number(normalized)) : value;
};
const errorText = (reason: unknown, fallback: string) => reason instanceof Error ? reason.message : fallback;

function Icon({name, size = 16}: {name: "down" | "sync" | "stop" | "search" | "close" | "film" | "arrow" | "play" | "save" | "clock" | "user"; size?: number}) {
  const paths = {
    down: "m5 8 5 5 5-5", sync: "M16.5 8a6.6 6.6 0 0 0-11-3L3 7m0-4v4h4m-3.5 5a6.6 6.6 0 0 0 11 3L17 13m0 4v-4h-4",
    stop: "M5 5h10v10H5z", search: "M14 14l4 4m-2.7-9A6.3 6.3 0 1 1 2.7 9a6.3 6.3 0 0 1 12.6 0Z",
    close: "m5 5 10 10M15 5 5 15", film: "M3 4h14v12H3zM7.5 7.5l4.5 2.5-4.5 2.5z",
    arrow: "m7 5 5 5-5 5", play: "m6.5 3.5 10 6.5-10 6.5z", save: "M5 3h10v14l-5-3-5 3z",
    clock: "M10 4v6l4 2m4-2a8 8 0 1 1-16 0 8 8 0 0 1 16 0Z",
    user: "M13.2 6.5a3.2 3.2 0 1 1-6.4 0 3.2 3.2 0 0 1 6.4 0ZM3.5 16.5c.6-3 3-4.6 6.5-4.6s5.9 1.6 6.5 4.6",
  };
  return <svg width={size} height={size} viewBox="0 0 20 20" fill="none" stroke="currentColor" strokeWidth="1.6"
    strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={paths[name]}/></svg>;
}

function Thumb({work, hero = false}: {work: Work; hero?: boolean}) {
  const [failed, setFailed] = useState("");
  const url = work.cover_url;
  const glyphs = Array.from(work.title.trim().replace(/^[#@]+/, "")).slice(0, 2).join("");
  const tone = Array.from(work.work_id).reduce((n, c) => (n + c.charCodeAt(0)) % 5, 0);
  return <span className={`aa-thumb aa-tone-${tone}${hero ? " aa-thumb-hero" : ""}`} aria-hidden="true">
    {url && failed !== url
      ? <img src={url} alt="" referrerPolicy="no-referrer" loading="lazy" onError={()=>setFailed(url)}/>
      : <span className="aa-tile-type">{glyphs || <Icon name="film"/>}</span>}
  </span>;
}

function sortableCount(value: string | null | undefined) {
  const match = value?.trim().replaceAll(",","").match(/^(\d+(?:\.\d+)?)\s*(千|万|亿|k|w|m)?$/i);
  const scale: Record<string,number> = {千:1e3, 万:1e4, 亿:1e8, k:1e3, w:1e4, m:1e6};
  return match ? Number(match[1]) * (scale[match[2]?.toLowerCase()] ?? 1) : 0;
}

function Ranking({copy, works, metric, primary = false, selector, onDetail}: {
  copy:PlatformCopy;
  works: Work[]; metric: Metric; primary?: boolean; selector?: ReactNode; onDetail:(work:Work)=>void;
}) {
  const {labels} = copy;
  const ranked = works.slice(0,5);
  const max = Math.max(1, ...ranked.map(w => sortableCount(w.display[metric])));
  return <section className={`aa-card aa-ranking ${primary ? "aa-primary-ranking" : "aa-side-ranking"}`}>
    <div className="aa-card-head"><div><h2>{labels[metric]}排行</h2><span className="aa-caption">截至最近同步 · 累计{labels[metric]}</span></div>
      {selector || <span className="aa-metric-symbol"><Icon name="play" size={20}/></span>}</div>
    {ranked.length ? <ol className="aa-rank-list">{ranked.map((work,i) =>
      <li key={work.work_id}><button type="button" className="aa-rank-row" title={work.title} onClick={()=>onDetail(work)}>
        <span className="aa-rank-index">{String(i+1).padStart(2,"0")}</span><Thumb work={work}/>
        <span className="aa-rank-copy"><span className="aa-work-title">{work.title}</span>
          {primary && <span className="aa-bar-track" aria-hidden="true"><i style={{width:`${Math.max(0,sortableCount(work.display[metric]))/max*100}%`}}/></span>}
        </span><strong className="aa-rank-value">{rendered(work.display,metric)}</strong>
      </button></li>)}</ol> : <p className="aa-empty">暂无可比较的{labels[metric]}数据。</p>}
  </section>;
}

function TrendChart({trend, metric, copy}: {trend: Trend; metric: Metric; copy:PlatformCopy}) {
  const {labels} = copy;
  const [inspected, inspect] = useState<number|null>(null);
  const points = trend.points;
  const exact = points.flatMap((p,i) => typeof p.metrics[metric] === "number" ? [i] : []);
  if (!exact.length) return <p className="aa-empty">这个时段还没有可对比的{labels[metric]}记录。</p>;
  const latest = exact[exact.length-1];
  const selected = inspected != null && exact.includes(inspected) ? inspected : latest;
  const values = exact.map(i=>Number(points[i].metrics[metric]));
  const min = Math.min(...values,0), max = Math.max(...values,0,1);
  const left=58, right=612, top=18, bottom=156;
  const x = (i:number) => left+(right-left)*i/Math.max(1,points.length-1);
  const y = (n:number) => bottom-(bottom-top)*(n-min)/(max-min);
  const traces: string[][] = [];
  for (const i of exact) {
    if (!i || points[i-1].metrics[metric] == null || !traces.length) traces.push([]);
    traces[traces.length-1].push(`${x(i)},${y(Number(points[i].metrics[metric]))}`);
  }
  const active = points[selected], value = Number(active.metrics[metric]);
  const dates = [...new Set([0,Math.floor((points.length-1)/2),points.length-1])];
  return <div className="aa-chart-block"><div className="aa-chart-number"><strong>{value>0?"+":""}{fmtNumber(value)}</strong>
    <span>{active.date.slice(5).replace("-","/")} · {active.coverage[metric] || 0} 条可比{copy.work}</span></div>
    <svg viewBox="0 0 630 184" role="img" aria-label={`逐日${labels[metric]}变化，${trend.start} 至 ${trend.end}`} onMouseLeave={()=>inspect(null)}>
      {[max,(max+min)/2,min].map((n,i)=><g key={i}><line x1={left} x2={right} y1={y(n)} y2={y(n)} className="aa-grid-line"/>
        <text x={left-10} y={y(n)+4} textAnchor="end">{Intl.NumberFormat("zh-CN",{notation:"compact",maximumFractionDigits:1}).format(n)}</text></g>)}
      {traces.map((segment,i)=><polyline key={i} points={segment.join(" ")} className="aa-trace"/>)}
      {exact.map(i=><g key={i} onMouseEnter={()=>inspect(i)}><circle cx={x(i)} cy={y(Number(points[i].metrics[metric]))} r={i===selected?4.5:2.8} className="aa-chart-dot"/>
        <rect x={x(i)-9} y={top} width="18" height={bottom-top+8} fill="transparent"><title>{points[i].date} · {fmtNumber(Number(points[i].metrics[metric]))}</title></rect></g>)}
      {dates.map(i=><text key={i} x={x(i)} y="179" textAnchor="middle">{points[i].date.slice(5).replace("-","/")}</text>)}
    </svg>
    <details className="aa-chart-data"><summary>查看逐日数据</summary><div><table>
      <thead><tr><th>日期（UTC）</th><th>{labels[metric]}变化</th><th>可比{copy.work}</th></tr></thead>
      <tbody>{points.map(p=><tr key={p.date}><td>{p.date}</td><td>{p.metrics[metric]!=null?fmtNumber(Number(p.metrics[metric])):"—"}</td><td>{p.coverage[metric]||0}</td></tr>)}</tbody>
    </table></div></details>
  </div>;
}

function followRate(work:Work){
  const plays=work.metrics?.play_count, follows=work.metrics?.follower_count;
  return plays!=null && plays>0 && follows!=null?(1000*follows/plays).toLocaleString("zh-CN",{maximumFractionDigits:2}):"—";
}
function WorkDrawer({copy,work,base,onClose,onOpenContent,onAuthError,onReview}:{
  onReview:()=>void; copy:PlatformCopy; work:Work; base:string; onClose:()=>void; onOpenContent:(id:string)=>void; onAuthError:Feedback;
}) {
  const {labels} = copy;
  const dialog=useRef<HTMLDialogElement>(null);
  const [history,setHistory]=useState<RecordPoint[]|null>(null);
  const [error,setError]=useState("");
  const [attempt,retry]=useState(0);
  const labelId=useId();
  useEffect(()=>{
    const el=dialog.current, trigger=document.activeElement;
    if(!el)return;
    el.showModal();
    return ()=>{ el.close(); if(trigger instanceof HTMLElement && trigger.isConnected)trigger.focus({preventScroll:true}); };
  },[]);
  useEffect(()=>{
    const controller=new AbortController();setHistory(null);setError("");
    void api<{items:RecordPoint[]}>(base+"/works/"+encodeURIComponent(work.work_id),{signal:controller.signal})
      .then(r=>{if(!controller.signal.aborted)setHistory(r.items);})
      .catch(reason=>{if(!controller.signal.aborted){if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);setError(errorText(reason,"暂时无法查看历次数据"));}});
    return ()=>controller.abort();
  },[work.work_id,base,attempt,onAuthError]);
  return <dialog ref={dialog} className="aa-drawer" aria-label={copy.work+"详情"} onCancel={e=>{e.preventDefault();onClose();}} onClick={e=>{
    if(e.target===e.currentTarget){const r=e.currentTarget.getBoundingClientRect();if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)onClose();}
  }}>
    <div className="aa-drawer-head"><h2>{copy.work}详情</h2><button type="button" onClick={onClose} aria-label={"关闭"+copy.work+"详情"}><Icon name="close"/></button></div>
    <div className="aa-drawer-body"><div className="aa-drawer-work"><Thumb work={work} hero/><div><span className="aa-caption">{stamp(work.published_at,false)} · {work.status || "状态未显示"}</span><h3>{work.title}</h3></div></div>
      {copy.name==="B站"&&<p className="aa-caption">投币 {work.display.coin_count??"—"} · 弹幕 {work.display.danmaku_count??"—"}</p>}
      <div className="aa-drawer-metrics">{metrics.map(k=><div key={k}><span>{labels[k]}</span><strong>{rendered(work.display,k)}</strong></div>)}</div>
      <p>作品新增关注　<strong>{work.display.follower_count??"平台未提供"}</strong>　每千次{labels.play_count}带来的关注　<strong>{followRate(work)}</strong></p>
      <button type="button" className="aa-action" onClick={()=>{onClose();onReview();}}>查看作品复盘 <Icon name="arrow"/></button>
      {work.content_id && <button type="button" className="aa-action" onClick={()=>{onClose();onOpenContent(work.content_id!);}}>打开关联内容 <Icon name="arrow"/></button>}
      <h3 id={labelId} className="aa-subtitle">历次数据</h3>
      {error?<p role="alert">{error} <button type="button" onClick={()=>retry(n=>n+1)}>重试</button></p>:history===null?<p role="status" className="aa-caption">正在读取记录…</p>:
        history.length?<div className="aa-history-scroll"><table aria-labelledby={labelId}><thead><tr><th>同步时间</th>{metrics.map(k=><th key={k}>{labels[k]}</th>)}{history.some(r=>r.display.follower_count!=null)&&<th>作品新增关注</th>}</tr></thead>
          <tbody>{history.map((item,i)=><tr key={item.observed_at+"-"+i}><td>{stamp(item.observed_at)}{item.source==="channel_csv"&&" · 导入"}</td>{metrics.map(k=><td key={k}>{rendered(item.display,k)}</td>)}{history.some(r=>r.display.follower_count!=null)&&<td>{item.display.follower_count??"—"}</td>}</tr>)}</tbody>
        </table></div>:<p className="aa-caption">还没有历史记录。</p>}
    </div>
  </dialog>;
}

function AccountWorks({account,identity,onAuthError,onOpenContent,onReview}:{
  onReview:(target:EpisodeTarget)=>void; account:Account; identity:(verified?:Identity)=>ReactNode; onAuthError:Feedback; onOpenContent:(id:string)=>void;
}) {
  const [summary,setSummary]=useState<Summary|null>(null);
  const [error,setError]=useState("");
  const [offset,setOffset]=useState(0);
  const [order,setOrder]=useState("published");
  const [days,setDays]=useState(7);
  const [fansTrend,setFansTrend]=useState(false);
  const [fansList,setFansList]=useState(false);
  const [input,setInput]=useState("");
  const [query,setQuery]=useState("");
  const [metric,setMetric]=useState<Metric>("play_count");
  const [rankMetric,setRankMetric]=useState<Metric>("collect_count");
  const [selected,open]=useState<Work|null>(null);
  const [revision,refresh]=useState(0);
  const [busy,setBusy]=useState(false);
  const [importResult,setImportResult]=useState("");
  const copy=platforms[account.platform];
  const {labels}=copy;
  const base="/content-center/account-analytics/"+account.platform+"/"+encodeURIComponent(account.id);
  const run=summary?.run;
  const reading=run?.state==="reading";
  useEffect(()=>{
    const timeout=setTimeout(()=>{setQuery(input.trim());setOffset(0);},200);
    return ()=>clearTimeout(timeout);
  },[input]);
  useEffect(()=>{
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    const load=async()=>{
      try{
        const params=new URLSearchParams({offset:String(offset),days:String(days),order,q:query});
        const result=await api<Summary>(base+"?"+params,{signal:controller.signal});
        if(controller.signal.aborted)return;
        setSummary(result);setError("");
        timer=setTimeout(load,result.run?.state==="reading"?1800:60000);
      }catch(reason){
        if(controller.signal.aborted)return;
        if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);
        setError(errorText(reason,"暂时无法读取账号数据"));
      }
    };
    void load();
    return ()=>{controller.abort();clearTimeout(timer);};
  },[base,offset,days,order,query,revision,onAuthError]);
  const importCSV=async(file:File)=>{
    setBusy(true);setError("");setImportResult("");
    try{
      if(file.size>2000000)throw new Error("文件超过 2 MB，请分批导入。");
      const text=new TextDecoder("utf-8",{fatal:true}).decode(await file.arrayBuffer());
      const result=await api<{added:number;unchanged:number}>(base+"/import",post({text}));
      setImportResult("已导入 "+result.added+" 条，跳过重复记录 "+result.unchanged+" 条。");
      refresh(n=>n+1);
    }catch(reason){
      if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);
      setError(reason instanceof TypeError?"请检查网络并确认文件为 UTF-8 编码。":errorText(reason,"导入未完成"));
    }finally{setBusy(false);}
  };
  const sync=async()=>{
    setBusy(true);setError("");
    try{await api(base+(reading?"/stop":"/sync"),post({}));refresh(n=>n+1);}
    catch(reason){if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);setError(errorText(reason,"同步未能完成"));}
    finally{setBusy(false);}
  };
  const points=summary?.trend?.points || [];
  const hasTrend=trendMetrics.some(k=>points.filter(p=>p.metrics[k]!=null).length>=2);
  const total=summary?.count??0;
  const matched=summary?.matched_count??total;
  const mismatch=run && run.total!=null && run.n!==run.total;
  const rankSelector=<select className="aa-filter" aria-label="排行指标" value={rankMetric} onChange={e=>setRankMetric(e.target.value as Metric)}>
    {metrics.filter(k=>hasTrend||k!=="play_count").map(k=><option key={k} value={k}>{labels[k]}</option>)}
  </select>;
  return <section className="aa-panel" aria-label={copy.name+"账号分析"}>
    <div className="aa-header">{identity(summary?.account)}
      <div className="aa-toolbar">
        {run&&<details className="aa-status"><summary aria-label="同步详情" title="查看同步详情"><i data-state={reading?"reading":mismatch||run.state==="partial"?"partial":"ready"}/>
          {reading?`正在同步 · ${run.n} 条`:mismatch||run.state==="partial"?"部分同步":"已同步"} <Icon name="down" size={13}/></summary>
          <div className="aa-status-popup"><strong>{run.message}</strong><span>本次读取 {fmtNumber(run.n)} 条{run.total!=null?` · 平台显示 ${fmtNumber(run.total)} 条`:""}</span><time>{stamp(run.updated)}</time></div></details>}
        <label className="aa-period"><Icon name="clock"/><select aria-label="统计周期" value={days} onChange={e=>setDays(Number(e.target.value))}><option value={7}>近 7 天</option><option value={30}>近 30 天</option></select></label>
        <button className="aa-sync" type="button" disabled={busy} onClick={()=>void sync()}><Icon name={reading?"stop":"sync"}/>{reading?"停止同步":"同步"+copy.work+"与数据"}</button>
      </div>
    </div>
    {error&&<div className="aa-alert" role="alert">{error}<button type="button" onClick={()=>refresh(n=>n+1)}>重试</button></div>}
    {account.platform==="wxSph"&&<details className="aa-import">
      <summary>补充视频号历史数据</summary>
      <p>请将官方数据整理为 UTF-8 CSV，最多 5000 行。视频号ID 必须与当前账号一致。时间按北京时间填写，例如 2026-12-01 08:30:00。指标填观测时的累计整数，未知留空。</p>
      <a download="视频号数据模板.csv" href={"data:text/csv;charset=utf-8,"+encodeURIComponent("\uFEFF视频号ID,作品ID,标题,发布时间,观测时间,播放量,点赞数,评论数,收藏数,转发数\r\n")}>下载模板</a>
      <label> 选择并导入 <input type="file" accept=".csv" disabled={busy||reading} onChange={e=>{const f=e.target.files?.[0];e.target.value="";if(f)void importCSV(f);}}/></label>
      <span role="status">{importResult}</span>
    </details>}
    {summary?.tracking&&<div className="aa-tracking" role="status">
      <strong>{summary.tracking.enabled?"自动跟踪已开启":"等待确认账号"}</strong>
      <span>{summary.tracking.enabled?"工作台运行时会发现新发布的"+copy.work+"，并在发布后第 1、3、7 天记录数据。":"请点击上方同步，在官方页面确认一次账号，即可自动跟踪。"}</span>
      {summary.tracking.notice&&<span className="aa-tracking-notice">{summary.tracking.notice} {summary.tracking.retry_after&&"下次重试："+stamp(summary.tracking.retry_after)}</span>}
      {Boolean(summary.tracking.missed)&&<span>近 7 天有 {summary.tracking.missed} 个节点未取得可用数据。可在单期复盘查看原因。下次观测时请保持工作台运行并登录平台账号。</span>}
      {summary.tracking.next_node&&<span>下一个观测节点截止于 {stamp(summary.tracking.next_node)}。</span>}
    </div>}
    {!summary&&!error&&<p className="aa-empty" role="status">正在读取账号数据…</p>}
    {summary && total===0 && <div className="aa-first"><Icon name="film" size={32}/><h2>这个账号还没有收录{copy.work}</h2>
      <p>{summary.tracking?.enabled?"工作台会自动发现该账号的新"+copy.work+"。想现在查看，也可以手动同步。":"点击上方「同步"+copy.work+"与数据」，在"+copy.name+"官方窗口确认账号。"}</p></div>}
    {summary&&<div className="aa-segments aa-view-switch" aria-label="趋势视图"><button aria-pressed={!fansTrend} onClick={()=>setFansTrend(false)}>作品概况</button><button aria-pressed={fansTrend} onClick={()=>setFansTrend(true)}>粉丝趋势</button></div>}
    {summary&&total===0&&fansTrend&&<AccountFollowerTrend data={summary.followers} days={days}/>}
    {summary && total>0 && <>
      <EpisodeOverview target={{platform:account.platform,accountId:account.id,workId:""}} revision={revision+(run?.updated?Date.parse(run.updated):0)} onReview={onReview} trend={fansTrend?<AccountFollowerTrend data={summary.followers} days={days}/>:hasTrend?<section className="aa-card aa-trend"><div className="aa-card-head"><div><h2>账号趋势</h2><span className="aa-caption">每日{labels[metric]}变化 · {summary.trend.start.slice(5)} 至 {summary.trend.end.slice(5)}（UTC）</span></div></div>
          <div className="aa-segments" aria-label="趋势指标">{trendMetrics.map(k=><button type="button" key={k} aria-pressed={k===metric} onClick={()=>setMetric(k)}>{labels[k]}</button>)}</div>
          <TrendChart copy={copy} key={metric+"-"+days} trend={summary.trend} metric={metric}/></section>:
          <Ranking copy={copy} works={summary.rankings?.play_count || []} metric="play_count" primary onDetail={open}/>} ranking={<Ranking copy={copy} works={summary.rankings?.[rankMetric] || []} metric={rankMetric} selector={rankSelector} onDetail={open}/>}/>
      {!hasTrend&&!fansTrend&&<p className="aa-observation-note"><Icon name="clock" size={14}/>近 {days} 天的跨日记录还不足以展示趋势。</p>}
      <section className="aa-library" aria-label={"账号"+copy.work+"列表"}>
        <div className="aa-library-head"><div className="aa-section-title"><h2>全部{copy.work}</h2><span>{fmtNumber(total)} 条</span></div>
          <div className="aa-list-tools"><div className="aa-segments" aria-label="作品列表视图"><button aria-pressed={!fansList} onClick={()=>{setFansList(false);setOrder("published");setOffset(0);}}>作品表现</button><button aria-pressed={fansList} onClick={()=>{setFansList(true);setOrder(summary.followers?.work_coverage?"follower_count":"published");setOffset(0);}}>涨粉表现</button></div><label className="aa-search"><Icon name="search"/><input type="search" aria-label={"搜索"+copy.work+"标题"} placeholder={"搜索"+copy.work+"标题"} value={input} onChange={e=>setInput(e.target.value)}/></label>
            <select className="aa-filter" aria-label={copy.work+"排序"} value={order} onChange={e=>{setOrder(e.target.value);setOffset(0);}}><option value="published">最新发布</option>
              {fansList?<><option value="follower_count" disabled={!summary.followers?.work_coverage}>作品新增关注最多</option><option value="follow_rate" disabled={!summary.followers?.rate_coverage}>每千次{labels.play_count}关注最多</option></>:metrics.map(k=><option key={k} value={k}>{labels[k]}最多</option>)}</select></div></div>
        {fansList&&<p className="aa-caption">截至各作品最近同步的累计数据。全账号 {summary.followers?.work_coverage??0} 条有精确新增关注，{summary.followers?.rate_coverage??0} 条可计算千次关注。</p>}
        {summary.items.length?<div className="aa-work-scroll"><table aria-label={"全部"+copy.work}><thead><tr><th>{copy.work}</th><th>平台状态</th>{fansList?<><th>{labels.play_count}</th><th>作品新增关注</th><th>每千次{labels.play_count}关注</th><th>最近观测</th></>:metrics.map(k=><th key={k}>{labels[k]}</th>)}</tr></thead>
          <tbody>{summary.items.map(work=><tr key={work.work_id}>
            <td><button type="button" className="aa-table-work" onClick={()=>open(work)} aria-label={work.title} title={work.title}><Thumb work={work}/><span><span className="aa-work-title">{work.title}</span>
              <time dateTime={work.published_at||undefined}>{stamp(work.published_at)}</time></span></button></td>
            <td><span className="aa-work-status" data-status={work.status==="已发布"?"published":work.status?"other":"missing"}>{work.status||"—"}</span></td>
            {fansList?<><td>{rendered(work.display,"play_count")}</td><td>{work.display.follower_count??"平台未提供"}</td><td>{followRate(work)}</td><td>{stamp(work.observed_at)}</td></>:metrics.map(k=><td key={k} className={work.display[k] && rendered(work.display,k)!=="—"?"aa-value":"aa-missing"}>{rendered(work.display,k)}</td>)}
          </tr>)}</tbody></table></div>:<p className="aa-empty">{(query?"没有找到匹配的":"当前页没有")+copy.work+"。"}</p>}
        {matched>0&&<div className="aa-pager"><span>{query?`匹配 ${fmtNumber(matched)} 条 · `:""}第 {Math.floor(offset/50)+1} / {Math.ceil(matched/50)} 页</span>
          <button type="button" disabled={offset===0} onClick={()=>setOffset(v=>Math.max(0,v-50))}>上一页</button>
          <button type="button" disabled={offset+50>=matched} onClick={()=>setOffset(v=>v+50)}>下一页</button></div>}
      </section>
    </>}
    {selected&&<WorkDrawer copy={copy} key={selected.work_id} work={selected} base={base} onReview={()=>onReview({platform:account.platform,accountId:account.id,workId:selected.work_id,initialMetric:fansList&&selected.display.follower_count!=null?(order==="follow_rate"?"follow_rate":"follower_count"):undefined})} onClose={()=>open(null)} onOpenContent={onOpenContent} onAuthError={onAuthError}/>}
  </section>;
}

export default function AccountAnalytics({id,select,onAuthError,onManual,onOpenContent,onManagePlatformAccounts,onReview}:{
  onReview:(target:EpisodeTarget)=>void; id:string;select:Dispatch<SetStateAction<string>>;
  onAuthError:Feedback;onManual:()=>void;onOpenContent:(id:string)=>void;onManagePlatformAccounts:()=>void;
}) {
  const [accounts,setAccounts]=useState<Account[]>([]);
  const [loading,setLoading]=useState(true);
  const [menu,setMenu]=useState(false);
  const [error,setError]=useState("");
  const [attempt,retry]=useState(0);
  const [failedAvatar,setFailedAvatar]=useState("");
  const root=useRef<HTMLDivElement>(null);
  const trigger=useRef<HTMLButtonElement>(null);
  const menuId=useId();
  const account=accounts.find(a=>a.id===id);
  const dismiss=()=>setMenu(false);
  useEffect(()=>{
    const controller=new AbortController();setLoading(true);
    void manualApi.accounts(controller.signal).then(r=>{
      if(controller.signal.aborted)return;
      const list=r.items.filter(supportsAccountAnalytics);setAccounts(list);
      select(current=>current || list[0]?.id || "");setError("");
    }).catch(reason=>{
      if(controller.signal.aborted)return;
      if(reason instanceof ApiError&&isAuthenticationError(reason))onAuthError(reason);
      setError(errorText(reason,"无法读取账号"));
    }).finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return ()=>controller.abort();
  },[attempt,onAuthError,select]);
  useEffect(()=>{
    if(!menu)return;
    const outside=(e:PointerEvent)=>{if(e.target instanceof Node&&!root.current?.contains(e.target))dismiss();};
    document.addEventListener("pointerdown",outside);
    return ()=>document.removeEventListener("pointerdown",outside);
  },[menu]);
  const manage=()=>{dismiss();onManagePlatformAccounts();};
  const identity=(verified?:Identity)=>{
    const platformName=account ? platforms[account.platform].name : "";
    const name=verified?.display_name||account?.nickname||"选择账号";
    const avatar=verified?.avatar_url||account?.avatar;
    return <div ref={root} className="aa-identity" onKeyDown={e=>{
    if(menu&&e.key==="Escape"){e.preventDefault();dismiss();trigger.current?.focus();}
  }}>
    <button type="button" ref={trigger} className="aa-account-toggle" aria-label={"切换"+platformName+"账号"} aria-expanded={menu} aria-controls={menuId} onClick={()=>{if(menu)dismiss();else setMenu(true);}}>
      <span className="aa-avatar">{avatar && failedAvatar!==avatar?<img src={avatar} alt="" referrerPolicy="no-referrer" onError={()=>setFailedAvatar(avatar)}/>:<Icon name="user" size={23}/>}</span>
      <span className="aa-account-copy"><span className="aa-account-name">{name} <Icon name="down" size={14}/></span><span className="aa-caption">{platformName && platformName+" · "}账号分析{account?.nickname && name!==account.nickname?" · "+account.nickname:""}</span></span>
    </button>
    {menu&&<div className="aa-menu" id={menuId} aria-label="账号选项">
      {accounts.length>0&&<div className="aa-account-options">{accounts.map(a=><button type="button" key={a.id} aria-pressed={a.id===id} onClick={()=>{select(a.id);dismiss();trigger.current?.focus();}}><span>{a.nickname}</span> <small>{platforms[a.platform].name}</small>{a.id===id&&<span aria-hidden="true">✓</span>}</button>)}</div>}
      <button type="button" onClick={manage}>管理发布账号 <Icon name="arrow" size={13}/></button>
      <button type="button" onClick={()=>{dismiss();onManual();}}>查看手工数据记录 <Icon name="arrow" size={13}/></button>
    </div>}
  </div>;};
  return <>
    {error&&<div className="aa-alert" role="alert">{error}<button type="button" onClick={()=>retry(n=>n+1)}>重新读取</button></div>}
    {account ? <AccountWorks key={account.id} account={account} identity={identity} onReview={onReview} onAuthError={onAuthError} onOpenContent={onOpenContent}/> :
      <section className="aa-panel"><div className="aa-header">{identity()}</div>{loading?<p className="aa-empty" role="status">正在读取账号…</p>:
        !error&&<div className="aa-first"><Icon name="user" size={34}/><h2>{accounts.length?"请选择发布账号":"暂无可分析的发布账号"}</h2><p>{accounts.length?"原账号暂不可用，可在上方选择其他账号。":"多渠道发布中的抖音、小红书、B站、视频号和快手账号会自动出现在这里。"}</p>
          <button type="button" className="aa-action" onClick={manage}>管理发布账号</button></div>}</section>}
  </>;
}
