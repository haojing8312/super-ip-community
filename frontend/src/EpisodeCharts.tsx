import {useEffect,useState,type ReactNode} from "react";
import {platformNames} from "./manual-publishing-api";
import {api} from "./api";
import type {EpisodeTarget} from "./EpisodeReviews";

type Channel={platform:string;work_id:string;account_name:string|null;display:Record<string,string|null>;published_at:string|null;observed_at:string};
type Overview={review_hint?:{status:string;value:number|null;baseline:number|null;coverage:number;series:string};item:{work_id:string;title:string;cover_url:string|null;published_at:string|null;display:Record<string,string|null>}|null;channels:Channel[]};
const date=(s:string|null)=>s?new Date(s).toLocaleString("zh-CN"):"待补充";
export function EpisodeOverview({target,revision,onReview,trend,ranking}:{target:EpisodeTarget;revision:number;trend?:ReactNode;ranking?:ReactNode;onReview?:(t:EpisodeTarget)=>void}){
  const url="/content-center/account-analytics/"+target.platform+"/"+encodeURIComponent(target.accountId)+"/episode-overview"+(target.workId?"?work_id="+encodeURIComponent(target.workId):"");
  const [result,setResult]=useState<{url:string;data:Overview}|null>(null),[error,setError]=useState("");
  useEffect(()=>{const abort=new AbortController();setError("");void api<Overview>(url,{signal:abort.signal}).then(data=>{if(!abort.signal.aborted)setResult({url,data});}).catch(e=>{if(!abort.signal.aborted)setError(e.message);});return()=>abort.abort();},[url,revision]);
  const data=result?.url===url?result.data:null, item=data?.item;
  if(error)return <><p role="alert">{error}</p>{onReview&&<div className="aa-overview">{trend}{ranking}</div>}</>;
  if(!item||!data)return null;
  const channel=data.channels.find(c=>c.platform===target.platform && c.work_id===item.work_id);
  return <>{onReview&&<div className="er-overview-grid"><section className="er-feature er-current"><div className="er-line"><h2>本期作品</h2><small className="er-muted">最近发布</small></div>
    <div className="er-identity">{item.cover_url&&<img src={item.cover_url} referrerPolicy="no-referrer" alt=""/>}<div><h3>{item.title}</h3><span className="er-muted">{platformNames[target.platform]} · {date(item.published_at)}</span></div></div>
    <div className="er-kpis">{[["play_count",target.platform==="xhs"?"浏览":"播放"],["collect_count","收藏"],["share_count","分享"]].map(([k,label])=><div key={k}><small>{label}</small><b>{channel?.display[k]??"—"}</b></div>)}</div>
    <button className="er-go" onClick={()=>onReview({...target,workId:item.work_id})}>打开单期复盘 <span aria-hidden="true">→</span></button></section>
    {trend}<aside className="er-summary"><h2>复盘摘要</h2>
      <p><small>本期 · 发布后第 3 天</small><strong>{data.review_hint?.value!=null?"每千次"+(target.platform==="xhs"?"浏览":"播放")+"收藏 "+data.review_hint.value.toLocaleString("zh-CN",{maximumFractionDigits:1}):data.review_hint?.status||"等待观测"}</strong></p>
      <p><small>同系列对照</small><strong>{data.review_hint?.baseline!=null?"中位数 "+data.review_hint.baseline.toLocaleString("zh-CN",{maximumFractionDigits:1})+" · "+data.review_hint.coverage+" 条可比":!data.review_hint?.series?"作品待归类":"合格样本 "+data.review_hint.coverage+" 条"}</strong></p>
      <details><summary>查看互动排行</summary>{ranking}</details></aside></div>}
    {onReview&&<div className="er-channel-cards" aria-label="本期各平台表现">{data.channels.map((c,i)=><article key={i}><span>{platformNames[c.platform]||c.platform} · {c.account_name||"已连接账号"}</span><b>{c.display.play_count??"—"}</b><small>本期累计{c.platform==="xhs"?"浏览":"播放"} · 收藏 {c.display.collect_count??"—"}</small></article>)}</div>}
    <section className="er-feature"><details open><summary>本期渠道明细 · {data.channels.length} 条平台记录</summary><div className="er-scroll"><table><thead><tr><th>平台账号</th><th>发布时间</th><th>播放 / 浏览</th><th>点赞</th><th>评论</th><th>收藏</th><th>分享</th><th>最近观测</th></tr></thead><tbody>{data.channels.map((c,i)=><tr key={i}><td>{platformNames[c.platform]||c.platform} · {c.account_name||"已连接账号"}</td><td>{date(c.published_at)}</td>{["play_count","like_count","comment_count","collect_count","share_count"].map(k=><td key={k}>{c.display[k]??"—"}</td>)}<td>{date(c.observed_at)}</td></tr>)}</tbody></table></div></details></section></>;
}
export type AgePoint={hours:number;current:{value:number|null;status:string};baseline:number|null;coverage:number};
export function AgeChart({nodes}:{nodes:AgePoint[]}){
 const vals=nodes.flatMap(n=>[n.current.value,n.baseline].filter((v):v is number=>v!=null));
 if(!vals.length)return <p className="er-muted">取得节点观测后可查看同期走势。</p>;
 const max=Math.max(1,...vals)*1.15,x=(h:number)=>46+(h-24)/144*460,y=(v:number)=>132-110*v/max;
 return <><svg className="er-chart" viewBox="0 0 550 162" role="img" aria-label="本期与同系列中位数的同期走势">
 {[0,.5,1].map(k=><g key={k}><line x1="46" x2="506" y1={y(k*max)} y2={y(k*max)}/><text x="40" y={y(k*max)+3} textAnchor="end">{Math.round(k*max)}</text></g>)}
 {["own","baseline"].map(series=><g key={series} className={series}>{nodes.map((n,i)=>{
 const val=series==="own"?n.current.value:n.baseline, prev=i>0?(series==="own"?nodes[i-1].current.value:nodes[i-1].baseline):null;
 return val==null?null:<g key={n.hours}>{prev!=null&&<line x1={x(nodes[i-1].hours)} x2={x(n.hours)} y1={y(prev)} y2={y(val)}/>}<circle cx={x(n.hours)} cy={y(val)} r="4"><title>第 {n.hours/24} 天 · {val.toLocaleString("zh-CN")}</title></circle></g>;
 })}</g>)}{nodes.map(n=><text key={n.hours} x={x(n.hours)} y="155" textAnchor="middle">第 {n.hours/24} 天</text>)}</svg><p className="er-muted">金色实线 · 本期　灰色虚线 · 同系列中位数</p></>;
}
