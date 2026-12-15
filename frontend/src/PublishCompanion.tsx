import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import PublishCopyText from './PublishCopyText';
import { api } from './api';
import { FileActions, outputFileAction } from './LocalFileActions';
import { notifyFailure } from './Notifications';
import { canEditManualCopy, manualApi, manualLabels, type ManualPlan, type ManualTarget, type ManualSurface } from './manual-publishing-api';
import { ManualCopyEditor } from './ManualCopyEditor';
import './manual-publishing.css';
import { formatManualTags } from './manual-publishing-api';
import { closeManualPage, manualPagesChanged } from './manual-publishing-api';
import ManualOpenPages from './ManualOpenPages';
import ManualCoverList from './ManualCoverList';

export function ManualTargetActions({plan,target,onChanged,onError,onNotice,onCompleted,closeAfter=false}:{plan:ManualPlan;target:ManualTarget;onChanged:(p:ManualPlan)=>void;onError:(e:unknown)=>void;onNotice?:(value:string)=>void;onCompleted?:()=>Promise<void>;closeAfter?:boolean}) {
  const [link,setLink]=useState(target.work_link||''),[linkTarget,setLinkTarget]=useState(target);
  const [busy,setBusy]=useState(false),[notice,setNotice]=useState('');const inFlight=useRef(false),request=useRef(crypto.randomUUID());
  useEffect(()=>{setLink(target.work_link||'');setNotice('');request.current=crypto.randomUUID();},[target.id]);
  useEffect(()=>{onNotice?.(notice);},[notice,onNotice]);
  const act=async(action:string,extra:Record<string,unknown>={})=>{if(inFlight.current)return;inFlight.current=true;setBusy(true);setNotice('正在保存记录…');try{
    const r=await manualApi.action(plan,action==='link'?linkTarget:target,action,extra,request.current);
    onChanged(r.plan);request.current=crypto.randomUUID();setNotice('记录已保存。平台审核状态未核验。');window.dispatchEvent(new Event('superip-manual-record-changed'));
    if(action==='confirm')try{await onCompleted?.();}catch(e){onError(e);setNotice('记录已保存，网页未确认关闭；可从已打开网页继续处理，无需重新发表。');}
  }catch(e){onError(e);setNotice('登记未能确认保存，请刷新原记录后继续；无需重新发表。');}finally{inFlight.current=false;setBusy(false);}};
  const confirm=(kind:'submitted'|'scheduled')=>void act('confirm',{account_and_content_confirmed:true,completion_kind:kind,work_link:target.work_link||''});
  return <div className="manual-receipt"><p><strong className={target.state==='confirmed_by_user'?'manual-confirmed':''}>{manualLabels[target.state]}</strong><small>平台审核状态未核验</small></p>
    <div className="manual-button-row">{target.state==='confirmed_by_user'?<button type="button" className="secondary" disabled={busy} onClick={()=>{if(window.confirm('只撤销工作台登记，不删除或修改平台作品。确定恢复待发布？'))void act('reopen');}}>撤销误登记</button>:<><button type="button" className="primary" disabled={busy} onClick={()=>confirm('submitted')}>{busy?'正在保存…':`我已在${target.platform_name}发布${closeAfter?'，登记并关闭网页':''}`}</button><details><summary>其他操作</summary><button type="button" className="text-button" disabled={busy} onClick={()=>confirm('scheduled')}>已在官网设置定时{closeAfter?'，登记并关闭网页':''}</button><button type="button" className="text-button" disabled={busy} onClick={()=>void act('defer')}>暂缓</button><button type="button" className="text-button" disabled={busy} onClick={()=>{if(window.confirm('跳过本清单的这个渠道？这不会改变官网作品。'))void act('skip');}}>跳过</button></details></>}</div>
    {(target.state==='confirmed_by_user'||target.state==='scheduled_by_user')&&<details onToggle={e=>{if(e.currentTarget.open){setLinkTarget({...target});setLink(target.work_link||'');request.current=crypto.randomUUID();}}}><summary>补充作品链接</summary><input value={link} onChange={e=>{setLink(e.target.value);request.current=crypto.randomUUID();}}/><button type="button" className="secondary" disabled={busy} onClick={()=>void act('link',{work_link:link.trim()})}>保存链接</button></details>}
    {target.state==='skipped_by_user'&&<button type="button" className="text-button" disabled={busy} onClick={()=>void act('reopen')}>恢复待办</button>}
    {!onNotice&&<p className="manual-status-slot" role="status">{notice}</p>}
  </div>;
}

type WorkspaceEvent={surface_id:string;plan_id:string;target_id:string;generation:string;visible:boolean;mode:string};

export default function PublishCompanion({userId}:{userId:string}) {
  const [context,setContext]=useState<WorkspaceEvent|null>(null),[plan,setPlan]=useState<ManualPlan|null>(null),[surface,setSurface]=useState<ManualSurface|null>(null),[error,setError]=useState(''),[notice,setNotice]=useState('');
  const [accounts,setAccounts]=useState<{id:string;label:string}[]>([]);const sequence=useRef(0),contextRef=useRef(context);contextRef.current=context;
  const [closeAfter,setCloseAfter]=useState(true),[closing,setClosing]=useState(false);const ending=useRef(false);
  const [editing,setEditing]=useState<ManualTarget|null>(null);
  useEffect(()=>{setContext(null);setPlan(null);const receive=(e:Event)=>{const value=(e as CustomEvent<WorkspaceEvent>).detail;if(value?.surface_id)setContext(value.visible?value:null);};window.addEventListener('superip-manual-surface',receive);return()=>window.removeEventListener('superip-manual-surface',receive);},[userId]);
  useEffect(()=>{document.body.classList.toggle('manual-companion-active',!!context);return()=>document.body.classList.remove('manual-companion-active');},[!!context]);
  useEffect(()=>{const n=++sequence.current;setError('');setNotice('');setPlan(null);setSurface(null);setEditing(null);setCloseAfter(true);if(!context)return;
    if(!context.plan_id.startsWith('account:'))void manualApi.get(context.plan_id).then(({plan:updated})=>{
      if(n===sequence.current)setPlan(updated);
    }).catch(e=>{if(n===sequence.current)setError(e instanceof Error?e.message:'无法读取清单');});
    else void manualApi.accounts().then(r=>{if(n===sequence.current)setAccounts(r.items.map(a=>({id:a.id,label:a.nickname})));}).catch(notifyFailure);
    const read=()=>api<{surface:ManualSurface}>(`/manual-publishing/surfaces/${encodeURIComponent(context.surface_id)}`).then(r=>{if(n===sequence.current)setSurface(r.surface);}).catch(e=>{if(n===sequence.current)setError(e instanceof Error?e.message:'页面连接已变化');});
    void read();const timer=window.setInterval(()=>void read(),2500);return()=>{sequence.current++;window.clearInterval(timer);};
  },[context?.surface_id,userId]);
  if(!context)return null;
  const target=plan?.id===context.plan_id?plan?.targets.find(t=>t.id===context.target_id):undefined;
  const report=(e:unknown)=>setError(e instanceof Error?e.message:'操作未完成，请重试。');
  const finish=async()=>{
    if(ending.current)return;ending.current=true;setClosing(true);setError('');setNotice('正在关闭网页，账号登录资料会保留…');
    try{await closeManualPage(context.surface_id);
      if(contextRef.current&&contextRef.current.surface_id!==context.surface_id)return;
      window.dispatchEvent(new CustomEvent('superip-manual-return',{detail:{plan_id:context.plan_id,user_id:userId}}));setContext(null);
    }finally{ending.current=false;setClosing(false);}
  };
  const returnToList=async()=>{if(contextRef.current?.surface_id!==context.surface_id)return;try{
    await manualApi.surface(context.surface_id,'hide');
    if(contextRef.current?.surface_id!==context.surface_id)return;
    manualPagesChanged();window.dispatchEvent(new CustomEvent('superip-manual-return',{detail:{plan_id:context.plan_id,user_id:userId}}));setContext(null);
  }catch(e){report(e);setNotice('记录已保留，返回清单未完成，请点击返回清单重试。');}};
  const copy=async(text:string,label:string)=>{try{await navigator.clipboard.writeText(text);setNotice(`${label}已复制，请在官网粘贴。`);}catch{setNotice('复制未完成，请直接选中文字复制。');}};
  const bodyFields=target?[['正文',target.body],['标签',formatManualTags(target.copy_guidance?.copy_tags??target.tags??[])]]:[];
  const platformCopy=target&&['douyin','wxSph','kuaishou'].includes(target.platform);
  const copyFields=target?.platform==='wxSph'?[['视频号短标题',target.short_title],...bodyFields]:
    target?.platform==='kuaishou'?[...bodyFields,['参考标题',target.title]]:target?[['标题',target.title],...bodyFields]:[];
  const assets=plan&&target?<><section className="manual-companion-asset"><h3>本次视频</h3><FileActions fileUrl={plan.preview_url}/><button type="button" className="text-button" onClick={()=>void outputFileAction(plan.preview_url,'copy-directory')}>复制视频所在目录</button></section>
    <section className="manual-companion-asset"><h3>本次封面</h3><ManualCoverList target={target}/></section></>:null;
  return createPortal(<section className="manual-companion-host"><header><h2>{target?'本次发布':'官方账号资料'}</h2><p>官网由你操作，素材和记录保留在这里。</p><ManualOpenPages key={`pages-${userId}`} /></header>
    <div className="manual-companion-scroll" key={context.surface_id}>
    {error&&<p role="alert" className="manual-error">{error}</p>}
    {surface?.state==='load_error'&&<p role="status">页面打开失败，素材和记录仍保留；可返回清单处理。</p>}
    {plan&&target?<><label>切换渠道<select value={target.id} onChange={e=>{const next=plan.targets.find(t=>t.id===e.target.value);if(next){setNotice('正在切换官方页面，请稍候。');void manualApi.open(plan,next).catch(report);}}}>{plan.targets.map(t=><option key={t.id} value={t.id}>{t.platform_name} · {t.account_name}</option>)}</select></label>
      <p className="manual-muted">目标账号：{target.account_name}。请核对官网实际登录账号。</p>{target.official_url&&<p className="manual-muted"><a href={target.official_url} target="_blank" rel="noreferrer">在系统浏览器打开</a>（需重新核对账号）</p>}
      {!platformCopy&&assets}
      {copyFields.map(([label,text])=><section className="manual-copy-block" key={`${target.id}:${label}`}><header><strong>{label}</strong><button type="button" className="text-button" disabled={!text} onClick={()=>void copy(text,label)}>复制{label}</button></header><PublishCopyText text={text} label={label} onCopy={copy}/></section>)}
      {platformCopy&&canEditManualCopy(target)&&<div className="manual-copy-feedback">
        {target.copy_guidance?.issues.map(issue=><p key={issue}>{issue}</p>)}
        <button type="button" className="text-button" onClick={()=>setEditing(target)}>编辑文案</button>
      </div>}
      {target.platform==='wxSph'&&<details className="manual-original-copy"><summary>查看原稿</summary><p>{target.title||plan.title}</p><p>{plan.body}</p></details>}
      {platformCopy&&assets}
      {editing?.id===target.id&&<ManualCopyEditor plan={plan} target={editing} onError={report} onClose={()=>setEditing(null)}
        onChanged={updated=>{if(contextRef.current?.surface_id!==context.surface_id)return;setPlan(updated);setNotice('文案已保存，请重新复制到官网表单。');}}/>}
      <p className="manual-muted">请在官网核对素材、AI声明与可见范围。这里不会自动填写或点击发布。</p>
    </>:context.plan_id.startsWith('account:')?<><h3>{accounts.find(a=>a.id===context.target_id)?.label||'当前账号资料'}</h3><p>在左侧官方页面完成登录。登录状态保存在此账号独立的浏览器资料中。</p><p className="manual-muted">请核对官网当前账号。完成登录后可关闭这个网页，账号登录资料会保留，之后可直接从发布清单打开。</p></>:<p role="status">正在读取本次素材…</p>}
    </div><footer>{plan&&target&&<><label className="manual-check"><input type="checkbox" checked={closeAfter} onChange={e=>setCloseAfter(e.target.checked)}/>登记后关闭网页，保留账号登录资料</label><ManualTargetActions key={target.id} plan={plan} target={target} onChanged={setPlan} onError={report} onNotice={setNotice} closeAfter={closeAfter} onCompleted={closeAfter?finish:returnToList}/></>}
      {context.plan_id.startsWith('account:')&&<button type="button" className="primary" disabled={closing} onClick={()=>void finish().catch(report)}>{closing?'正在关闭…':'完成登录并关闭网页'}</button>}
      <p className="manual-status-slot" role="status">{notice}</p><div className="manual-button-row"><button type="button" className="secondary" disabled={closing} onClick={()=>void returnToList()}>返回工作台，保留网页</button><button type="button" className="text-button" disabled={closing} onClick={()=>{if(window.confirm('关闭网页可能中断官网上传或丢失未保存内容，账号登录资料会保留。确定关闭？'))void finish().catch(report);}}>关闭网页</button></div></footer>
  </section>,document.body);
}
