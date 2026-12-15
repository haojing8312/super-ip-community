export type FollowersTrend = {
  latest: {observed:string; display:string; total:number|null}|null;
  baseline: {observed:string; total:number}|null; end: {observed:string; total:number}|null;
  net:number|null; points:{date:string;delta:number|null}[];
  work_coverage:number; rate_coverage:number;
};

const signed=(value:number)=> (value>0?"+":"")+value.toLocaleString("zh-CN");
const utc=(value:string)=>new Date(value).toISOString().slice(0,16).replace("T"," ");

export default function AccountFollowerTrend({data,days}:{data?:FollowersTrend;days:number}){
  const points=data?.points||[], peak=Math.max(1,...points.map(p=>Math.abs(p.delta??0)));
  return <section className="aa-card aa-fan-trend" aria-label="账号粉丝趋势">
    <h2>账号粉丝趋势</h2><div className="aa-fan-kpis"><div><small>当前粉丝总数</small><strong>{data?.latest?.total!=null?data.latest.total.toLocaleString("zh-CN"):data?.latest?.display??"—"}</strong></div>
    <div><small>近 {days} 天净涨粉</small><strong>{data?.net!=null?signed(data.net):"—"}</strong></div></div>
    {data?.latest?<p className="aa-caption">最近观测 {utc(data.latest.observed)} UTC</p>:<p className="aa-caption">尚未取得账号粉丝总数，平台提供数据后会在同步时记录。</p>}
    {data?.net!=null&&data.baseline&&data.end?<p className="aa-caption">{utc(data.baseline.observed)}（{data.baseline.total.toLocaleString("zh-CN")} 人）至 {utc(data.end.observed)}（{data.end.total.toLocaleString("zh-CN")} 人） · UTC</p>:
      <p className="aa-caption">需要基准日和今天的精确粉丝总数才能计算净变化。</p>}
    {points.some(p=>p.delta!=null)&&<><small className="aa-caption">每日净增减（人）</small><div className="aa-fan-chart" aria-label="每日净增减，UTC">{points.map(p=><div key={p.date} role="img" aria-label={p.date+" "+(p.delta==null?"缺少观测":signed(p.delta)+" 人")} title={p.date+" · "+(p.delta==null?"缺少相邻两日观测":signed(p.delta)+" 人")}>
      {p.delta!=null&&<i className={p.delta<0?"loss":""} style={{height:Math.max(1,Math.abs(p.delta)/peak*46)+"%"}}/>}</div>)}</div>
      <small className="aa-caption">{points[0].date} 至 {points[points.length-1].date} · 缺少相邻两日记录时留空</small></>}
  </section>;
}
