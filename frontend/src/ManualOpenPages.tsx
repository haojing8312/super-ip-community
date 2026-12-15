import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { closeManualPage, manualApi, manualPagesChanged, type ManualSurface } from './manual-publishing-api';
import './manual-publishing.css';

export const manualPageState:Record<string,string>={opening:'正在打开',visible:'显示中',retained:'已保留',closing:'正在关闭',load_error:'网页需要处理',failed:'打开失败',host_unavailable:'等待桌面连接'};

export function useManualPages(active=true) {
  const [pages,setPages]=useState<ManualSurface[]>([]),[error,setError]=useState('');
  useEffect(()=>{
    if(!active)return;
    let alive=true,inFlight=false;
    const read=async()=>{if(inFlight)return;inFlight=true;try{
      const result=await manualApi.pages();
      if(alive){setPages(result.items||[]);setError('');}
    }catch(reason){if(alive)setError(reason instanceof Error?reason.message:'无法读取已打开网页');}finally{inFlight=false;}};
    void read();const timer=window.setInterval(()=>void read(),2500);
    window.addEventListener('superip-manual-pages-changed',read);window.addEventListener('superip-manual-surface',read);window.addEventListener('focus',read);
    return()=>{alive=false;window.clearInterval(timer);window.removeEventListener('superip-manual-pages-changed',read);window.removeEventListener('superip-manual-surface',read);window.removeEventListener('focus',read);};
  },[active]);
  return {pages,error};
}

export default function ManualOpenPages({active=true}:{active?:boolean}) {
  const {pages,error}=useManualPages(active);
  const [open,setOpen]=useState(false),[busy,setBusy]=useState(''),[notice,setNotice]=useState('');
  const dialog=useRef<HTMLDialogElement>(null),inFlight=useRef(false);
  useEffect(()=>{const node=dialog.current;if(open&&!node?.open)node?.showModal();if(!open&&node?.open)node.close();},[open]);
  const run=async(page:ManualSurface,close=false)=>{
    if(inFlight.current)return;
    if(close&&page.state!=='failed'&&!window.confirm(`关闭 ${page.label||'这个账号'} 的网页？未保存内容或正在上传的文件可能丢失，账号登录资料会保留。`))return;
    inFlight.current=true;setBusy(page.id);setNotice(close?'正在关闭网页…':'正在切换网页…');
    try{if(close){await closeManualPage(page.id);setNotice('网页已关闭，账号登录资料已保留。');}
      else{await manualApi.surface(page.id,'focus');manualPagesChanged();setOpen(false);setNotice('');}
    }catch(reason){setNotice(reason instanceof Error?reason.message:'操作未完成，请重试。');}
    finally{inFlight.current=false;setBusy('');}
  };
  const count=pages.filter(page=>page.state!=='failed').length;
  return <><button type="button" className="manual-pages-trigger" onClick={()=>{setOpen(true);manualPagesChanged();}}>已打开网页 <span>{count}</span></button>
    {createPortal(<dialog ref={dialog} className="manual-pages-dialog" aria-label="已打开网页" onCancel={()=>setOpen(false)} onClose={()=>setOpen(false)}>
      <header><h2>已打开网页</h2><button type="button" className="text-button" onClick={()=>setOpen(false)}>收起</button></header>
      <p className="manual-muted">切换会保留原网页。关闭网页后，账号登录资料仍然保留。</p>
      {error&&<p role="alert" className="manual-error">{error}</p>}
      {count>=8&&<p className="manual-muted">保留的网页较多，关闭暂时不用的网页可以减少电脑资源占用。</p>}
      <div className="manual-open-page-list">{pages.map(page=><article key={page.id} data-state={page.state}>
        <div><strong>{page.label||'官方网页'}</strong><small>{page.plan_id.startsWith('account:')?'账号登录':'发布清单'} · {manualPageState[page.state]||'已保留'}</small></div>
        <div className="manual-button-row"><button type="button" className="secondary" disabled={!!busy||['opening','closing','failed','host_unavailable'].includes(page.state)} onClick={()=>void run(page)}>切换到网页</button>
          <button type="button" className="text-button" disabled={!!busy||page.state==='closing'||page.state==='host_unavailable'} onClick={()=>void run(page,true)}>{busy===page.id?'正在处理…':page.state==='failed'?'移除提示':'关闭网页'}</button></div>
      </article>)}</div>
      {!pages.length&&!error&&<p className="manual-muted">没有保留的网页，可从平台账号或发布清单打开。</p>}
      <p className="manual-status-slot" role="status">{notice}</p>
    </dialog>,document.body)}</>;
}
