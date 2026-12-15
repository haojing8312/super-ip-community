import { useEffect, useRef, useState } from 'react';
import { api } from './api';
import { manualApi, manualPagesChanged, occupiedSurface, platformNames, platformIcons, supportsAccountAnalytics, type ManualAccount } from './manual-publishing-api';
import { useManualPages, manualPageState } from './ManualOpenPages';
import './manual-publishing.css';

export default function ManualPublishAccounts({active=true,onChanged,onError,onViewAccountData}:{active?:boolean;onChanged?:()=>void;onError:(error:unknown)=>void;onViewAccountData?:(accountId:string)=>void}) {
  const [items,setItems]=useState<ManualAccount[]>([]),[platform,setPlatform]=useState('douyin'),[label,setLabel]=useState('');
  const inFlight=useRef(false),request=useRef(crypto.randomUUID());
  const [conflict,setConflict]=useState('');
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState('');
  const {pages}=useManualPages(active);
  const load=()=>manualApi.accounts().then(r=>setItems(r.items)).catch(onError);
  useEffect(()=>{if(active)void load();},[active]);
  const add=async()=>{if(inFlight.current||!label.trim())return;inFlight.current=true;setBusy(true);try{
    await api('/manual-publishing/accounts',{method:'POST',body:JSON.stringify({request_id:request.current,platform,label:label.trim()})});
    setLabel('');request.current=crypto.randomUUID();await load();onChanged?.();setNotice('账号资料已创建，可在官方页面登录。');
  }catch(e){onError(e);}finally{inFlight.current=false;setBusy(false);}};
  const open=async(id:string)=>{if(busy)return;setConflict('');setBusy(true);setNotice('正在打开官方账号页面…');try{
    const existing=pages.find(page=>page.account_id===id&&page.state!=='failed');
    if(existing)await manualApi.surface(existing.id,'focus');
    else await api(`/manual-publishing/accounts/${encodeURIComponent(id)}/open`,{method:'POST'});
    manualPagesChanged();
    setNotice('已请求打开；请在官方页面登录并核对账号。');
  }catch(e){setConflict(occupiedSurface(e));onError(e);setNotice(e instanceof Error?e.message:'页面未能打开，请重试。');}finally{inFlight.current=false;setBusy(false);}};
  return <section className="manual-publishing"><h2>平台账号资料</h2><p className="manual-muted">每份资料使用独立的内置浏览器。名称由你填写，登录和身份以官方页面为准。</p>
    <div className="manual-account-create"><label>平台<select value={platform} disabled={busy} onChange={e=>{setPlatform(e.target.value);request.current=crypto.randomUUID();}}>{Object.entries(platformNames).map(([id,name])=><option key={id} value={id}>{name}</option>)}</select></label>
      <label>账号名称<input value={label} maxLength={120} disabled={busy} onChange={e=>{setLabel(e.target.value);request.current=crypto.randomUUID();}} placeholder="例如：品牌主账号"/></label>
      <button type="button" className="primary" disabled={busy||!label.trim()} onClick={()=>void add()}>添加账号资料</button></div>
    <p className="manual-status-slot" role="status">{notice}{conflict&&<button type="button" className="text-button" onClick={()=>void manualApi.surface(conflict,'focus').catch(onError)}>回到原页面</button>}</p>
    <div className="manual-account-list">{items.map(a=>{const page=pages.find(p=>p.account_id===a.id);return <div className="manual-account-row" key={a.id}><img src={`/platform-icons/${platformIcons[a.platform]}.png`} alt=""/><div><strong>{platformNames[a.platform]} · {a.nickname}</strong><small>{a.identity_source==='user_named'?'用户命名的账号资料':'沿用原账号资料'} · 请在官网核对身份</small><small>{page?manualPageState[page.state]||'已保留':'网页未打开'}</small></div><button type="button" className="secondary" disabled={busy||page?.state==='closing'||page?.state==='opening'} onClick={()=>void open(a.id)}>{page&&page.state!=='failed'?'回到官方页面':'前往官方页面'}</button>{onViewAccountData && supportsAccountAnalytics(a) && <button type="button" className="text-button" onClick={()=>onViewAccountData(a.id)}>查看账号数据</button>}{a.official_url&&<a href={a.official_url} target="_blank" rel="noreferrer" title="系统浏览器需自行核对账号，不共享内置登录">系统浏览器</a>}</div>;})}</div>
  </section>;
}
