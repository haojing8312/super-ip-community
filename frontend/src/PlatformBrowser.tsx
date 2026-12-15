import { useEffect, useState } from 'react';
import { api, ApiError, type BenchmarkSource } from './api';
import { isAuthenticationError } from './feedback-policy';
import './platform-browser.css';

export type BrowserJob = {id:string;status:string;message:string;imported_source_id?:string;input:{platform:string;operation:string};result?:{title?:string;items:unknown[];text:string;observed_at:string}|null};
export async function showPlatformPage() {
  const bridge=(window as unknown as {pywebview?:{api?:{show_platform_browser?:()=>Promise<unknown>}}}).pywebview?.api;
  if (!bridge?.show_platform_browser) throw new Error('请在桌面工作台中打开平台页面。');
  await bridge.show_platform_browser();
}

export default function PlatformBrowser({active,onAuthError,onImported}:{active:boolean;onAuthError:(error:unknown)=>void;onImported:()=>void}) {
  const [available,setAvailable]=useState(false),[jobs,setJobs]=useState<BrowserJob[]>([]);
  const [platform,setPlatform]=useState<'douyin'|'xiaohongshu'>('douyin');
  const [accounts,setAccounts]=useState<{id:string;nickname:string;selected:boolean}[]>([]);
  const [accountId,setAccountId]=useState('');
  useEffect(()=>{if(!active)return;let live=true;setAccountId('');setAccounts([]);
    void api<{items:{id:string;nickname:string;selected:boolean}[]}>(`/browser/accounts?platform=${platform}`).then(v=>{if(live){setAccounts(v.items);setAccountId(v.items.find(a=>a.selected)?.id||'');}}).catch(e=>{if(live)fail(e);});
    return()=>{live=false;};},[active,platform]);
  const [kind,setKind]=useState<'account'|'work'>('account'),[url,setUrl]=useState('');
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const [startupFailure,setStartupFailure]=useState(false);
  const [saved,setSaved]=useState<Record<string,boolean>>({});
  const fail=(e:unknown)=>{if(e instanceof ApiError&&isAuthenticationError(e))onAuthError(e);else setError(e instanceof Error?e.message:'读取未完成，请重试。');};
  useEffect(()=>{if(!active)return;let alive=true;let pending=false;
    const load=async()=>{if(pending)return;pending=true;try{const v=await api<{available:boolean;jobs:BrowserJob[];startup_failure?:unknown}>('/browser/status');if(alive){setAvailable(v.available);setJobs(v.jobs);setStartupFailure(!!v.startup_failure);}}catch(e){if(alive)fail(e);}finally{pending=false;}};
    void load();const timer=window.setInterval(()=>void load(),2000);return()=>{alive=false;window.clearInterval(timer);};
  },[active]);
  async function start(connect=false,paused=false){setBusy(true);setError('');try{const v=await api<{job:BrowserJob}>('/browser/jobs',{method:'POST',body:JSON.stringify({request_id:crypto.randomUUID(),platform,operation:connect?'connect':kind,url:connect?'':url,start_paused:paused,background:!connect,account_id:accountId||null})});setJobs(previous=>[v.job,...previous.filter(j=>j.id!==v.job.id)]);}catch(e){fail(e);}finally{setBusy(false);}}
  async function importResult(id:string){setBusy(true);setError('');try{await api<{source:BenchmarkSource}>(`/browser/jobs/${id}/import`,{method:'POST'});setSaved(v=>({...v,[id]:true}));onImported();}catch(e){fail(e);}finally{setBusy(false);}}
  async function chooseAccount(id:string){setBusy(true);try{await api('/browser/account',{method:'PUT',body:JSON.stringify({platform,account_id:id})});setAccountId(id);}catch(e){fail(e);}finally{setBusy(false);}}
  return <section className="platform-browser-section" aria-label="平台资料读取">
    <div className="platform-browser-heading"><h2>平台资料</h2><span>{available?'内置浏览器可用':'等待桌面窗口连接'}</span><button className="secondary" disabled={busy||!available} onClick={()=>void start(true,true)}>手动打开平台</button></div>
    <div className="platform-browser-inputs">
      <select aria-label="读取平台" disabled={busy} value={platform} onChange={e=>setPlatform(e.target.value as typeof platform)}><option value="douyin">抖音</option><option value="xiaohongshu">小红书</option></select>
      {accounts.length>0&&<select aria-label="平台登录账号" disabled={busy} value={accountId} onChange={e=>void chooseAccount(e.target.value)}>{accounts.map(a=><option key={a.id} value={a.id}>{a.nickname}</option>)}</select>}
      <button className="secondary" disabled={busy||!available} onClick={()=>void start(true)}>连接{platform==='douyin'?'抖音':'小红书'}</button>
      <select aria-label="资料类型" value={kind} onChange={e=>setKind(e.target.value as typeof kind)}><option value="account">账号主页</option><option value="work">作品链接</option></select>
      <input aria-label="平台资料链接" value={url} onChange={e=>setUrl(e.target.value)} placeholder="粘贴账号主页或作品链接"/>
      <button className="primary" disabled={busy||!available||!url.trim()} onClick={()=>void start()}>读取资料</button>
    </div>
    {error&&<p role="alert" className="error">{error}</p>}
    {!available&&startupFailure&&<p role="alert" className="error">平台窗口未能启动。请重新打开工作台；仍失败时，在帮助与诊断中导出故障资料。</p>}
    <p className="platform-browser-help">登录成功后自动确认连接；资料在后台读取。需要登录或验证时会提示你处理。</p>
    <div className="platform-browser-jobs" aria-live="polite">{jobs.slice(0,3).map(j=><div key={j.id}><span>{j.result?.title|| (j.input.platform==='douyin'?'抖音':'小红书')} · {j.message}</span>
      {j.result&&<small>{j.result.items.length} 条作品 · {new Date(j.result.observed_at).toLocaleString()}</small>}
      {j.status==='waiting_user'&&<button className="secondary" onClick={()=>void showPlatformPage().catch(fail)}>去完成登录或验证</button>}
      {['queued','reading','waiting_user'].includes(j.status)?<button className="secondary" onClick={()=>void api(`/browser/jobs/${j.id}/cancel`,{method:'POST'}).catch(fail)}>停止</button>:
       j.input.operation!=='connect'&&['succeeded','partial'].includes(j.status)&&<button className="secondary" disabled={busy||saved[j.id]||!!j.imported_source_id} onClick={()=>void importResult(j.id)}>{saved[j.id]||j.imported_source_id?'已保存到对标资料':'保存为对标资料'}</button>}
    </div>)}</div>
  </section>;
}
