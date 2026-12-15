import {useEffect,useRef,useState} from 'react';
import {ApiError} from '../api';
import {isAuthenticationError} from '../feedback-policy';
import {useConfirmDialog} from '../ConfirmDialog';
import {useLocalDraft} from '../localDraft';
import MediaPreview from '../MediaPreview';
import {FileDownloadLink,outputFileAction} from '../LocalFileActions';
import {acceptedProductionJob,productionAssetFile,productionFile,type ProductionContext,type ProductionStartInput,productionApi} from '../production-api';
import type {TitleCoverApi,TitleCoverState,VideoFrameAsset,FrameTimeline} from '../title-cover-api';
import './final-video.css';

type Draft={at:number;frame?:VideoFrameAsset;ratio:string;fit?:'contain'|'cover';intro:number;pending?:ProductionStartInput;awaiting?:ProductionStartInput};
const valid=(v:unknown):v is Draft=>{const d=v as Draft;return !!d&&Number.isFinite(d.at)&&d.at>=0&&['9:16','3:4','16:9','4:3'].includes(d.ratio)&&[0,.5,1,2].includes(d.intro)&&(!d.fit||['cover','contain'].includes(d.fit))&&(!d.frame||typeof d.frame.id==='string'&&typeof d.frame.source_sha256==='string'&&Number.isInteger(d.frame.frame_index))&&(!d.pending||d.pending.kind==='cover'&&typeof d.pending.request_id==='string');};
export function frameTime(at:number){const ms=Math.max(0,Math.round(at*1000));return `${String(Math.floor(ms/60000)).padStart(2,'0')}:${String(Math.floor(ms/1000)%60).padStart(2,'0')}.${String(ms%1000).padStart(3,'0')}`;}
const sizes:Record<string,[number,number]>={'9:16':[1080,1920],'3:4':[1080,1440],'16:9':[1920,1080],'4:3':[1440,1080]};

export default function FinalVideoStudio({context,value,userId,workspaceApi,jobsApi,blocked,coverText,onText,onPrepare,onRefresh,onBusy,onAuthError,jobFile=productionFile}:{
 context:ProductionContext;value:TitleCoverState;userId:string;workspaceApi:TitleCoverApi;jobsApi:Pick<typeof productionApi,'start'|'cancel'>;blocked:boolean;coverText:string;
 onText:(text:string)=>void;onPrepare:(frame?:VideoFrameAsset,ai?:boolean)=>Promise<TitleCoverState>;onRefresh:()=>Promise<void>;onBusy:(busy:boolean)=>void;onAuthError:(error:unknown)=>void;jobFile?:typeof productionFile;
}){
 const source=value.source_job_id||'';
 const initialCover=context.jobs.find(j=>j.id===context.workspace.selected.cover&&j.status==='succeeded');
 const initialRatio=initialCover?.output?.width&&initialCover.output.height?initialCover.output.width/initialCover.output.height:9/16;
 const local=useLocalDraft<Draft>({userId,kind:`final-video:${context.project_id}:${source}`,initialValue:()=>({at:0,ratio:initialRatio>1.2&&initialRatio<1.45?'4:3':initialRatio>.9?'16:9':initialRatio>.65?'3:4':'9:16',intro:0}),validate:valid});
 const draft=local.value, video=useRef<HTMLVideoElement>(null),alive=useRef(true),epoch=useRef(0),lock=useRef(false);
 const [timeline,setTimeline]=useState<FrameTimeline|null>(null),[loading,setLoading]=useState(false),[busy,setBusy]=useState(''),[error,setError]=useState(''),[notice,setNotice]=useState('');
 const [timeText,setTimeText]=useState(frameTime(draft.at));
 const [introPreview,setIntroPreview]=useState('');
 const confirm=useConfirmDialog(true);
 const invalid=['error','conflict'].includes(local.status.state);
 const pendingJob=context.jobs.find(j=>j.request_id===draft.pending?.request_id);
 const completed=context.jobs.find(j=>j.request_id===draft.awaiting?.request_id);
 const attempted=useRef('');
 const working=context.jobs.find(j=>j.source_job_id===source&&j.kind==='cover'&&['queued','running'].includes(j.status));
 const selected=context.jobs.find(j=>j.id===context.workspace.selected.cover&&j.kind==='cover'&&j.source_job_id===source&&j.status==='succeeded'&&!j.stale);
 const channelCover=value.slots.find(s=>s.ready&&s.file_url);
 const cover=selected||context.jobs.find(j=>j.id===channelCover?.job_id&&j.status==='succeeded'&&!j.stale);
 const shownCover=cover||context.jobs.find(j=>j.id===context.workspace.selected.cover&&j.kind==='cover'&&j.source_job_id===source&&j.status==='succeeded');
 const currentFrame=draft.frame?.source_job_id===source&&(!timeline||draft.frame.source_sha256===timeline.source_sha256)?draft.frame:undefined;
 const finalOptions=cover?.inputs.options;
 const coverNeedsUpdate=!!cover&&Math.abs((cover.output?.width||1)/(cover.output?.height||1)-sizes[draft.ratio][0]/sizes[draft.ratio][1])>.015||!!cover&&(finalOptions?.channel_slots as string[]|undefined)?.includes('general:final')===true&&(finalOptions?.cover_text!==coverText||!!currentFrame&&finalOptions?.person_asset_id!==currentFrame.id||finalOptions?.engine==='local'&&finalOptions.background_fit!==(draft.fit||'contain'));
 const disabled=blocked||invalid||!!busy||!!working||!!draft.pending;
 const callbacks=useRef({onRefresh,onAuthError,onPrepare});callbacks.current={onRefresh,onAuthError,onPrepare};
 useEffect(()=>{alive.current=true;return()=>{alive.current=false;epoch.current++;};},[]);
 useEffect(()=>{onBusy(!!busy||!!draft.pending);return()=>onBusy(false);},[!!busy,!!draft.pending,onBusy]);
 useEffect(()=>{if(pendingJob)local.update(d=>({...d,pending:undefined}));},[pendingJob?.id]);
 useEffect(()=>{
  if(completed?.status==='succeeded'&&!completed.stale&&attempted.current!==completed.id&&!busy&&!blocked){attempted.current=completed.id;void applyCompleted();}
  if(completed&&['failed','interrupted','cancelled'].includes(completed.status)){setError(completed.error?.message||'封面未完成，已有结果仍保留');local.update(d=>({...d,awaiting:undefined}));}
 },[completed?.id,completed?.status,completed?.stale,busy,blocked]);
 useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>setNotice(''),4000);return()=>clearTimeout(timer);},[notice]);
 const fail=(e:unknown)=>{if(!alive.current)return;setError(e instanceof Error?e.message:'操作未完成，已有视频和封面仍保留');if(isAuthenticationError(e))callbacks.current.onAuthError(e);};
 async function browse(position:{at?:number;frame_index?:number}){
  if(!source)return;const request=++epoch.current;setLoading(true);setError('');
  try{const result=await workspaceApi.frames(context.project_id,source,position);if(!alive.current||request!==epoch.current||result.source_job_id!==source)return;
   setTimeline(result);setTimeText(frameTime(result.at));local.update(d=>({...d,at:result.at}));
   if(video.current&&Math.abs(video.current.currentTime-result.at)>.003)video.current.currentTime=result.at;
  }catch(e){if(request===epoch.current)fail(e);}finally{if(alive.current&&request===epoch.current)setLoading(false);}
 }
 useEffect(()=>{void browse({at:draft.at});},[source]);
 async function action(name:string,run:()=>Promise<void>){if(lock.current)return;lock.current=true;setBusy(name);setError('');try{await run();}catch(e){fail(e);}finally{lock.current=false;if(alive.current)setBusy('');}}
 async function applyCompleted(){if(!completed||!draft.awaiting)return;await action('apply',async()=>{
  const payload=draft.awaiting;
  if(!payload)throw new Error('生成请求已更新，请重新核对');
  if(payload.options.person_asset_id!==currentFrame?.id||payload.options.cover_text!==coverText||payload.options.width!==sizes[draft.ratio][0])throw new Error('生成期间设置已有修改，结果已保留，请核对后再制作');
  const latest=await workspaceApi.get(context.project_id);
  await workspaceApi.selectFinal(context.project_id,{expected_version:latest.version,source_job_id:source,cover_job_id:completed.id});
  if(alive.current)local.update(d=>({...d,awaiting:undefined}));await callbacks.current.onRefresh();
 });}
 async function choose(){await action('frame',async()=>{
  const latest=await workspaceApi.get(context.project_id);
  const result=await workspaceApi.frame(context.project_id,{expected_version:latest.version,source_job_id:source,at:timeline?.at??draft.at,...(timeline?{frame_index:timeline.index}:{})});
  if(!alive.current)return;
  if(result.asset.source_job_id!==source)throw new Error('视频已更新，请重新选择画面');
  if(!local.update(d=>({...d,at:result.asset.at,frame:result.asset})))throw new Error('选帧草稿暂未保存，请重试');
  setNotice(`已选 ${frameTime(result.asset.at)}，可直接做封面或交给AI设计`);
 });}
 async function generate(engine:'local'|'codebuddy'){
  await action('cover',async()=>{
   let payload=draft.pending;
   if(!payload){
    if(!currentFrame)throw new Error('请先点击“用当前画面做封面”，确认所需画面');
    if(engine==='codebuddy'&&context.capabilities.cover?.ai_available===false)throw new Error('请先在设置中连接AI工具');
    if(engine==='codebuddy'&&!await confirm({title:'AI设计封面',message:'本次使用WorkBuddy账号额度，生成1张封面。',details:['将使用已确认的视频画面作为参考，生成后可继续修改。','准确费用以工具账号实际计费为准。'],confirmLabel:'确认生成',cancelLabel:'取消'}))return;
    const latest=await callbacks.current.onPrepare(currentFrame,engine==='codebuddy');
    if(latest.source_job_id!==source)throw new Error('视频已更新，已选画面保留，请重新核对');
    const [width,height]=sizes[draft.ratio];
    payload={request_id:crypto.randomUUID(),project_id:context.project_id,kind:'cover',source_job_id:source,options:{engine,width,height,at:currentFrame.at,channel_slots:['general:final'],person_mode:'selected',person_asset_id:currentFrame.id,cover_text:coverText,auto_select:false,instruction:latest.instruction||'',
     ...(engine==='local'?{background_asset_id:currentFrame.id,background_fit:draft.fit||'contain',layers:coverText.trim()?[{text:coverText,x:width/2,y:height*.78,font_size:width*.075,color:'#E4C88C',rotation:0}]:[]}: {instruction:latest.instruction||''})}};
    if(!local.update(d=>({...d,pending:payload,awaiting:payload})))throw new Error('请求暂未保存，尚未开始生成');
   }
   try{const response=await jobsApi.start(payload);acceptedProductionJob(response,payload);if(alive.current)local.update(d=>({...d,pending:undefined}));}
   catch(e){if(e instanceof ApiError&&e.status>0&&e.status<500&&alive.current)local.update(d=>({...d,pending:undefined}));throw e;}
   await callbacks.current.onRefresh();if(alive.current)setNotice('已提交封面制作，原成片保持不变');
  });
 }
 async function delivery(previewOnly=false){await action('export',async()=>{
  if(!cover||coverNeedsUpdate)throw new Error('请先按当前设置制作封面，原视频仍可单独下载');
  const latest=await callbacks.current.onPrepare();
  const result=await workspaceApi.delivery(context.project_id,{expected_version:latest.version,source_job_id:source,cover_job_id:cover.id,intro_seconds:draft.intro});
  if(previewOnly&&result.preview_url){if(alive.current)setIntroPreview(result.preview_url);}else await outputFileAction(result.file_url,'save');
 });}
 const step=(delta:number)=>{if(timeline&&!loading)void browse({frame_index:Math.max(0,Math.min(timeline.count-1,timeline.index+delta))});};
 const seekTime=()=>{const match=/^(?:(\d+):)?(\d{1,2})(?:\.(\d{1,3}))?$/.exec(timeText);if(!match){setError('请输入分:秒.毫秒，例如00:12.400');return;}const at=Number(match[1]||0)*60+Number(match[2])+Number((match[3]||'').padEnd(3,'0'))/1000;if(timeline&&Math.abs(timeline.at-at)<.000001)return;void browse({at});};
 if(!source)return <section className="fv-empty">请先选用剪辑成片，再选择封面画面。</section>;
 return <section className="fv-workspace" aria-label="最终视频与封面">
  <header className="fv-heading"><div><h2>最终视频</h2><p>视频、封面，一起完成。</p></div><button className="fv-primary" disabled={disabled||!cover||coverNeedsUpdate} onClick={()=>void delivery()}>{busy==='export'?'正在导出…':'导出成品'}</button></header>
  {(error||invalid)&&<p role="alert" className="fv-error">{error||local.status.message}{invalid&&<button onClick={local.reload}>重新读取草稿</button>}</p>}
  {draft.pending&&<p role="status">原封面提交尚未确认，当前设置已保留。<button disabled={!!busy||blocked} onClick={()=>void generate('local')}>核对并恢复原封面提交</button></p>}
  {completed?.status==='succeeded'&&draft.awaiting&&<button disabled={disabled} onClick={()=>void applyCompleted()}>选用已完成封面</button>}
  {notice&&<p role="status" className="fv-notice">{notice}</p>}
  <div className="fv-columns"><section className="fv-video"><h3>视频预览</h3><p>预览最终视频效果，选择合适的画面作为封面。</p>
   <MediaPreview ref={video} src={workspaceApi.videoUrl(context.project_id)} controls playsInline preload="metadata" onLoadedMetadata={()=>{if(video.current)video.current.currentTime=draft.at;}} onPause={()=>{if(video.current)void browse({at:video.current.currentTime});}} onSeeked={()=>{if(video.current&&Math.abs(video.current.currentTime-(timeline?.at??-1))>.003)void browse({at:video.current.currentTime});}}/>
   <div className="fv-player-actions"><span>{frameTime(timeline?.at??draft.at)} / {frameTime(timeline?.duration||0)}</span><button disabled={disabled||loading||!timeline} onClick={()=>void choose()}>{busy==='frame'?'正在读取画面…':'用当前画面做封面'}</button><FileDownloadLink fileUrl={workspaceApi.videoUrl(context.project_id)}>单独保存视频</FileDownloadLink></div>
  </section><aside className="fv-cover"><h3>当前封面</h3><p>{currentFrame?`已选画面 ${frameTime(currentFrame.at)}`:'先在视频中选择画面'}</p>
   <div className="fv-cover-stage" style={{aspectRatio:sizes[draft.ratio].join('/')}}>{shownCover?<img src={jobFile(shownCover)} alt="当前视频封面"/>:currentFrame?<img src={productionAssetFile(currentFrame)} alt="已确认的视频画面"/>:<p>选择视频画面后，制作你的封面</p>}</div>
   {shownCover&&!cover&&<p role="status">当前修改尚未应用，仍展示此前封面，请制作新版后导出。</p>}
   {coverNeedsUpdate&&<p role="status">封面设置已有修改，请制作新版后导出；原封面仍保留。</p>}
   <div className="fv-ratios" aria-label="封面比例">{Object.keys(sizes).map(ratio=><button key={ratio} disabled={disabled} aria-pressed={draft.ratio===ratio} onClick={()=>local.update(d=>({...d,ratio}))}>{ratio}</button>)}</div>
   <details className="fv-cover-tuning"><summary>调整文字与裁剪</summary><label className="fv-text">封面文字<input value={coverText} disabled={disabled} maxLength={200} placeholder="选填，可直接使用原画面" onChange={e=>onText(e.target.value)}/></label><label>画面适配<select aria-label="画面适配" disabled={disabled} value={draft.fit||'contain'} onChange={e=>local.update(d=>({...d,fit:e.target.value as 'contain'|'cover'}))}><option value="contain">保留完整画面</option><option value="cover">填满封面，居中裁剪</option></select></label><small>裁剪可改变画面边缘，生成前请核对主体位置。</small></details>
   <div className="fv-cover-actions"><button className="fv-primary" disabled={disabled||!currentFrame} onClick={()=>void generate('local')}>直接用作封面</button><button disabled={disabled||!currentFrame} onClick={()=>void generate('codebuddy')}>AI设计封面</button></div>
   {working&&<p role="status">{working.stage||'正在制作封面'}，已有视频与封面仍保留。</p>}
   <small>选画面不消耗生图额度；AI设计另行确认。</small>
  </aside></div>
  <section className="fv-picker" aria-label="从视频选画面" onKeyDown={e=>{if(e.target instanceof HTMLInputElement||disabled)return;if(e.key==='ArrowLeft'||e.key==='ArrowRight'){e.preventDefault();step(e.key==='ArrowLeft'?-1:1);}}}>
   <div className="fv-picker-heading"><h3>从视频选画面</h3><span>{loading?'正在读取真实画面…':'拖动定位，再逐帧微调'}</span>{error&&<button onClick={()=>void browse({at:draft.at})}>重新读取画面</button>}</div>
   <div className="fv-global">{timeline?.global.map(f=><button key={f.index} disabled={disabled} aria-label={`定位到${frameTime(f.at)}`} aria-pressed={timeline.index===f.index} onClick={()=>void browse({frame_index:f.index})}><img loading="lazy" src={f.file_url} alt=""/></button>)}</div>
   <label className="fv-scrubber">视频位置<input aria-label="视频位置" type="range" min={0} max={Math.max(0,(timeline?.duration||.001)-.001)} step=".001" value={draft.at} disabled={disabled} onChange={e=>{const at=Number(e.target.value);local.update(d=>({...d,at}));setTimeText(frameTime(at));}} onPointerUp={()=>void browse({at:draft.at})} onKeyUp={()=>void browse({at:draft.at})}/></label>
   <div className="fv-endpoints"><span>00:00</span><span>{frameTime(timeline?.duration||0)}</span></div>
   <div className="fv-fine"><span>精细选帧</span><button aria-label="上一帧" disabled={disabled||loading||!timeline||timeline.index===0} onClick={()=>step(-1)}>上一帧</button><div className="fv-nearby">{timeline?.nearby.map(f=><button key={f.index} aria-label={`画面${f.index+1} ${frameTime(f.at)}`} aria-pressed={timeline.index===f.index} disabled={disabled} onClick={()=>void browse({frame_index:f.index})}><img src={f.file_url} alt=""/></button>)}</div><button aria-label="下一帧" disabled={disabled||loading||!timeline||timeline.index>=timeline.count-1} onClick={()=>step(1)}>下一帧</button></div>
   <label className="fv-time">精确时间<input aria-label="精确时间" value={timeText} disabled={disabled} onChange={e=>setTimeText(e.target.value)} onBlur={seekTime} onKeyDown={e=>{if(e.key==='Enter')seekTime();}}/></label>
  </section>
  <footer className="fv-export"><span>成品视频.mp4 ＋ 封面.jpg <small>保存为同一个成品资料包</small></span><label><input type="checkbox" checked={draft.intro>0} disabled={disabled} onChange={e=>local.update(d=>({...d,intro:e.target.checked?1:0}))}/>封面加入片头</label>{draft.intro>0&&<label>片头时长<select aria-label="片头时长" disabled={disabled} value={draft.intro} onChange={e=>local.update(d=>({...d,intro:Number(e.target.value)}))}>{[.5,1,2].map(n=><option key={n} value={n}>{n}秒</option>)}</select><small>导出增加{draft.intro}秒，原成片保留</small><button disabled={disabled||!cover} onClick={()=>void delivery(true)}>预览片头效果</button></label>}</footer>
  {introPreview&&<section aria-label="片头效果预览"><h3>含封面片头的成品预览</h3><MediaPreview src={introPreview} controls style={{width:'100%',maxHeight:400}}/><button onClick={()=>setIntroPreview('')}>收起预览</button></section>}
 </section>;
}
