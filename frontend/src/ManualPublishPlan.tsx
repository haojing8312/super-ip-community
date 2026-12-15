import MediaPreview from "./MediaPreview";
import { useCallback, useEffect, useRef, useState } from 'react';
import { api, type MediaJob } from './api';
import type { PublishInitialMetadata } from './PublishStudio';
import { FileActions } from './LocalFileActions';
import { ManualCopyEditor } from './ManualCopyEditor';
import ManualPublishAccounts from './ManualPublishAccounts';
import { canEditManualCopy, manualApi, parseManualTags, formatManualTags, occupiedSurface, manualLabels, platformIcons, platformNames, type ManualAccount, type ManualPlan, type ManualTarget } from './manual-publishing-api';
import { ManualTargetActions } from './PublishCompanion';
import ManualCoverList from './ManualCoverList';
import './manual-publishing.css';

export function ManualPlanDetail({plan,onChanged,onError}:{plan:ManualPlan;onChanged:(plan:ManualPlan)=>void;onError:(error:unknown)=>void}) {
  const [conflict,setConflict]=useState('');
  const [opening,setOpening]=useState(''),[notice,setNotice]=useState(''),[selected,setSelected]=useState<ManualTarget|null>(null);
  const [editing,setEditing]=useState<ManualTarget|null>(null);
  const pageFailed=plan.targets.some(t=>t.surface&&['failed','load_error','host_unavailable'].includes(t.surface.state));
  const waitingForPage=plan.targets.some(t=>t.surface&&!['failed','closed'].includes(t.surface.state));
  useEffect(()=>{
    if(!waitingForPage)return;
    let live=true;
    const timer=window.setInterval(()=>void manualApi.get(plan.id).then(r=>{
      if(!live)return;onChanged(r.plan);
    }).catch(e=>{if(live)onError(e);}),2000);
    return()=>{live=false;window.clearInterval(timer);};
  },[waitingForPage,plan.id,onChanged]);
  const open=async(target:ManualTarget)=>{if(opening)return;setConflict('');setOpening(target.id);setNotice('正在打开官方页面，本次素材仍可使用。');try{
    await manualApi.open(plan,target);setNotice('已请求打开官方页面；工作台不会自动上传或发表。');
    onChanged((await manualApi.get(plan.id)).plan);
  }catch(e){setConflict(occupiedSurface(e));onError(e);setNotice('未能打开页面，请按提示处理原操作。');}finally{setOpening('');}};
  const eventLabels:Record<string,string>={created:'创建清单',adopted:'接入原发布记录',open_requested:'请求打开官方页面',confirm:'登记发布结果',reopen:'撤销登记／恢复待办',defer:'暂缓',skip:'跳过',link:'补充作品链接',edit:'修改文案'};
  const done=plan.targets.filter(t=>t.state==='confirmed_by_user').length;
  return <section className="manual-publishing">
    <header className="manual-heading"><div><h2>{plan.title||'本次多平台发布'}</h2><p>准备好素材，在各平台官方页面发布，再回来登记。</p></div><div><span>{done} / {plan.targets.length} 个账号已确认</span><button type="button" className="text-button" onClick={()=>void manualApi.get(plan.id).then(r=>{onChanged(r.plan);setNotice('本机记录已更新；未查询平台。');}).catch(onError)}>刷新记录</button></div></header>
    <div className="manual-source"><MediaPreview src={plan.preview_url} controls preload="metadata"/><div><strong>本次视频</strong><p className="manual-muted">本清单保留独立素材副本与文案。</p><FileActions fileUrl={plan.preview_url}/></div></div>
    <p className="manual-status-slot" role="status">{pageFailed?'官方页面未能打开，请重新打开或使用系统浏览器。':notice}{conflict&&<button type="button" className="text-button" onClick={()=>void manualApi.surface(conflict,'focus').catch(onError)}>回到该账号原页面</button>}</p>
    <div className="manual-target-list">{plan.targets.map(t=><article className="manual-target-row" key={t.id}>
      <img src={`/platform-icons/${platformIcons[t.platform]}.png`} alt=""/><div><strong>{t.platform_name} · {t.account_name}</strong><small>{(t.platform==='wxSph'?t.short_title:t.title)||t.copy_guidance?.issues[0]||'使用正文发布'}</small>
        <button type="button" className="text-button" onClick={()=>setEditing(t)} disabled={!canEditManualCopy(t)}>编辑文案</button></div>
      <div><span className={t.state==='confirmed_by_user'?'manual-confirmed':''}>{manualLabels[t.state]}</span><small>{t.surface?.state==='opening'?'官方页面启动中':t.surface&&['failed','load_error','host_unavailable'].includes(t.surface.state)?'官方页面未能打开':t.surface?'原页面已保留':'由你在官方页面完成'}</small></div>
      <div className="manual-row-actions"><button type="button" className="secondary" disabled={!!opening||t.surface?.state==='opening'} onClick={()=>void open(t)}>{opening===t.id||t.surface?.state==='opening'?'正在打开…':t.surface?.state==='failed'?'重新打开官方页面':t.surface?'继续官方页面':'前往官方发布'}</button><button type="button" className="text-button" onClick={()=>setSelected(t)}>登记与记录</button>{t.surface&&t.surface.state!=='failed'&&<button type="button" className="text-button" onClick={()=>{if(window.confirm('结束本次页面可能中断官网上传或丢失未保存内容。确定结束？'))void manualApi.surface(t.surface!.id,'end',true).then(()=>setNotice('正在结束页面，记录会自动更新。')).catch(onError);}}>结束页面</button>}{t.official_url&&<a href={t.official_url} target="_blank" rel="noreferrer" title="系统浏览器可能使用不同账号，请自行核对">系统浏览器</a>}</div>
    </article>)}</div>
    {selected&&<div className="manual-detail-actions"><header><h3>{selected.platform_name} · {selected.account_name}</h3><button type="button" className="text-button" onClick={()=>setSelected(null)}>收起</button></header><ManualCoverList target={plan.targets.find(t=>t.id===selected.id)!}/><ManualTargetActions key={selected.id} plan={plan} target={plan.targets.find(t=>t.id===selected.id)!} onChanged={onChanged} onError={onError}/></div>}
    {!!plan.events?.length&&<details className="manual-audit"><summary>操作记录（最近100条）</summary><ol>{plan.events.map((event,index)=><li key={index}><time>{new Date(event.created_at).toLocaleString('zh-CN',{hour12:false})}</time><span>{eventLabels[event.kind]||'更新记录'}</span><span>{plan.targets.find(t=>t.id===event.target_id)?.account_name||'本次清单'}{event.payload.state?' · '+(manualLabels[event.payload.state]||event.payload.state):''}</span></li>)}</ol></details>}
    {editing&&<ManualCopyEditor plan={plan} target={editing} onClose={()=>setEditing(null)} onError={onError}
      onChanged={updated=>{onChanged(updated);setNotice('文案已保存，请重新复制到官网表单。');}}/>}
  </section>;
}

export default function ManualPublishPlan({active,userId,job,initialMetadata,initialPlanId,allowedPlatform,workflowRunId,onSubmitted,onError}:{active:boolean;userId:string;job?:MediaJob|null;initialMetadata?:PublishInitialMetadata;initialPlanId?:string;allowedPlatform?:string;workflowRunId?:string;onSubmitted:(id:string)=>void;onError:(e:unknown)=>void}) {
  const [accounts,setAccounts]=useState<ManualAccount[]>([]),[chosen,setChosen]=useState<string[]>([]),[plan,setPlan]=useState<ManualPlan|null>(null),[plans,setPlans]=useState<ManualPlan[]>([]);
  const [title,setTitle]=useState(initialMetadata?.title??job?.title??''),[body,setBody]=useState(initialMetadata?.body??job?.script??''),[busy,setBusy]=useState(false),[manage,setManage]=useState(false);
  const [total,setTotal]=useState(0),[tags,setTags]=useState(formatManualTags(initialMetadata?.tags||[]));
  const [cover,setCover]=useState('');
  const request=useRef(crypto.randomUUID()),generation=useRef(0),copyEdited=useRef(false);
  const loadAccounts=useCallback(()=>manualApi.accounts().then(r=>setAccounts(r.items)).catch(onError),[onError]);
  useEffect(()=>{if(!active)return;const n=++generation.current;void loadAccounts();if(initialPlanId)void manualApi.get(initialPlanId).then(r=>{if(generation.current===n)setPlan(r.plan);}).catch(onError);else if(!job)void manualApi.list().then(r=>{if(generation.current===n){setPlans(r.items);setTotal(r.total);}}).catch(onError);return()=>{generation.current++;};},[active,userId,initialPlanId,job?.id]);
  useEffect(()=>{const returned=()=>{if(plan)void manualApi.get(plan.id).then(r=>setPlan(r.plan)).catch(onError);};window.addEventListener('superip-manual-record-changed',returned);return()=>window.removeEventListener('superip-manual-record-changed',returned);},[plan?.id,onError]);
  const create=async()=>{if(!job||busy||!chosen.length)return;setBusy(true);try{
    const channels:Record<string,string>={wxSph:'wechat_channels',xhs:'xiaohongshu'};
    const targets=accounts.filter(a=>chosen.includes(a.id)).map(a=>{const key=channels[a.platform]||a.platform;return {platform:a.platform,account_id:a.id,cover_data_url:cover?undefined:initialMetadata?.channelCovers?.[key],covers:cover?[]:initialMetadata?.channelCoverVariants?.[key]||[]};});
    const r=await api<{plan:ManualPlan}>('/manual-publishing/plans',{method:'POST',body:JSON.stringify({request_id:request.current,media_job_id:job.id,title,body,tags:parseManualTags(tags),organize_copy:true,copy_source:copyEdited.current?undefined:initialMetadata?.copySource,cover_data_url:cover||initialMetadata?.coverDataUrl,targets,workflow_run_id:workflowRunId}),signal:AbortSignal.timeout(180000)});
    setPlan(r.plan);onSubmitted(r.plan.id);
  }catch(e){onError(e);}finally{setBusy(false);}};
  if(plan)return <>{!initialPlanId&&<button type="button" className="text-button" onClick={()=>{setPlan(null);void manualApi.list().then(r=>{setPlans(r.items);setTotal(r.total);}).catch(onError);}}>← 返回清单列表</button>}<ManualPlanDetail plan={plan} onChanged={setPlan} onError={onError}/></>;
  if(!job)return <section className="manual-publishing"><h2>发布清单与记录</h2>{plans.length?plans.map(p=><button type="button" className="manual-history-item" key={p.id} onClick={()=>void manualApi.get(p.id).then(r=>setPlan(r.plan)).catch(onError)}><strong>{p.title||'未命名发布清单'}</strong><span>{p.counts.confirmed_by_user||0} / {p.targets.length} 个账号已确认</span><small>{new Date(p.created_at).toLocaleString()}</small></button>):<p>还没有人工发布清单，请从已完成的成片准备发布。</p>}{plans.length<total&&<button type="button" className="secondary" disabled={busy} onClick={()=>{setBusy(true);void manualApi.list(plans.length).then(r=>{setPlans(old=>[...old,...r.items]);setTotal(r.total);}).catch(onError).finally(()=>setBusy(false));}}>读取更多记录</button>}</section>;
  const allowed=({xiaohongshu:'xhs',wechat_channels:'wxSph'} as Record<string,string>)[allowedPlatform||'']||allowedPlatform;
  return <section className="manual-publishing"><h2>准备多平台发布</h2><p className="manual-muted">一次整理素材和文案，在官方页面完成发布。这里不会自动向平台上传。</p>
    <label>统一标题<input disabled={busy} value={title} onChange={e=>{setTitle(e.target.value);copyEdited.current=true;request.current=crypto.randomUUID();}}/></label><label>视频简介<textarea aria-label="视频简介" disabled={busy} rows={5} value={body} onChange={e=>{setBody(e.target.value);copyEdited.current=true;request.current=crypto.randomUUID();}}/></label>
    <label>标签<input disabled={busy} value={tags} onChange={e=>{setTags(e.target.value);request.current=crypto.randomUUID();}} placeholder="#标签1 #标签2"/></label>
    <label>统一封面（选填）<input disabled={busy} type="file" accept="image/png,image/jpeg" onChange={e=>{const file=e.target.files?.[0];if(!file)return;if(file.size>10*1024*1024){onError(new Error('封面不能超过10 MiB'));return;}const reader=new FileReader();reader.onload=()=>{setCover(String(reader.result));request.current=crypto.randomUUID();};reader.onerror=()=>onError(new Error('封面读取失败'));reader.readAsDataURL(file);}}/></label>{cover&&<img className="manual-cover" src={cover} alt="统一封面预览"/>}
    <h3>选择目标账号</h3><div className="manual-choices">{accounts.filter(a=>!allowed||a.platform===allowed).map(a=><label key={a.id}><input disabled={busy} type="checkbox" checked={chosen.includes(a.id)} onChange={e=>{setChosen(old=>e.target.checked?[...old,a.id]:old.filter(id=>id!==a.id));request.current=crypto.randomUUID();}}/><img src={`/platform-icons/${platformIcons[a.platform]}.png`} alt=""/>{platformNames[a.platform]} · {a.nickname}</label>)}</div>
    <button type="button" className="text-button" onClick={()=>setManage(!manage)}>{manage?'收起账号资料':'添加／管理账号资料'}</button>{manage&&<ManualPublishAccounts onError={onError} onChanged={()=>void loadAccounts()}/>}
    <p className="manual-status-slot" role="status">{busy?'正在保存本次素材副本并检查文件，请稍候；没有向平台提交。':''}</p><button type="button" className="primary" disabled={busy||!chosen.length} onClick={()=>void create()}>{busy?'正在准备清单…':'生成发布清单'}</button>
  </section>;
}
