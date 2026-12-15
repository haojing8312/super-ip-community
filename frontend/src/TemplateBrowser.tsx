import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ProductionModal } from './production/common';
import MediaPreview from './MediaPreview';
import type { EditEffect } from './edit-effects-api';
import './template-browser.css';
import { MotionGitGuide } from './MotionGitGuide';
import { presenterLabel, presenterDescription } from './template-presenter';
import { templateDurationLabel, templateTimeLabel, templateSampleNote } from './template-library-selection';
import TemplateLibraryUpdate from './TemplateLibraryUpdate';
import type { TemplateLibrarySnapshot } from './template-library-state';

export { templateCategory } from './template-browser-model';
import { templateCategory, templateIdentity as identity, filterTemplates, recommendTemplates, templateNeedsPreparation, templateAspects, templateAspectLabel, type TemplateBrowseState } from './template-browser-model';
import { useTemplateBrowsing } from './useTemplateBrowsing';
export function templateMismatch(item: EditEffect, mode?: 'presenter'|'narration', duration?: number, requiredAspect?: string) {
  const reasons: string[] = [];
  if (requiredAspect && templateAspects(item).length && !templateAspects(item).includes(requiredAspect)) reasons.push(`此模板为${templateAspectLabel(item)}，本次视频为${requiredAspect === 'landscape' ? '横屏' : '竖屏'}。`);
  if (mode && !(item.modes||['presenter']).includes(mode)) reasons.push(mode==='presenter'?'此模板使用纯配音来源。':'此模板需要人物视频。');
  if (typeof duration==='number' && typeof item.max_seconds==='number' && duration>item.max_seconds+.05) reasons.push(`当前来源 ${templateTimeLabel(duration)}，此模板最长支持 ${templateTimeLabel(item.max_seconds)}。`);
  if (typeof duration==='number' && typeof item.min_seconds==='number' && duration<item.min_seconds-.05) reasons.push(`当前来源较短，此模板至少需要 ${templateTimeLabel(item.min_seconds)}。`);
  return reasons.join(' ');
}
export const timeLabel=templateTimeLabel;
type Props={aspectLabel?:string;onEditAspect?:()=>void;items:EditEffect[];selected:string[];onChoose:(id:string)=>void|Promise<void>;hasSource:boolean;mode?:'presenter'|'narration';duration?:number;sourceLabel?:string;busy?:boolean;disabled?:boolean;storageKey:string;active:boolean;details?:(item:EditEffect)=>ReactNode;onSync:()=>void;updateState?:TemplateLibrarySnapshot; browseKey?:string; selectionMode?:'single'|'multiple'; compact?:boolean; onBrowse?:()=>void; requiredAspect?:string; hideUnavailablePersonal?:boolean};
export default function TemplateBrowser(props:Props) {
  const {items,selected,hasSource,mode,duration,busy,disabled,active}=props;
  const {prefs,persist,browse,updateBrowse}=useTemplateBrowsing(props.storageKey,props.browseKey || 'library');
  const {query,category,aspect,kind,section}=browse;
  const scroller=useRef<HTMLDivElement>(null);
  const setFilter=(patch:Partial<TemplateBrowseState>)=>{updateBrowse({...patch,limit:12,scroll:0});if(scroller.current)scroller.current.scrollTop=0;};
  const setQuery=(query:string)=>setFilter({query}),setCategory=(category:string)=>setFilter({category}),setAspect=(aspect:string)=>setFilter({aspect}),setKind=(kind:string)=>setFilter({kind}),setSection=(section:string)=>setFilter({section});
  useLayoutEffect(()=>{if(active&&scroller.current)scroller.current.scrollTop=browse.scroll;},[active,props.storageKey,props.browseKey]);
  const [attempt,setAttempt]=useState(0);
  const [detail,setDetail]=useState<string|null>(null),[playing,setPlaying]=useState(false),[loading,setLoading]=useState(false),[failed,setFailed]=useState(false);
  useEffect(()=>{if(!active){setDetail(null);setPlaying(false);}},[active]);
  const mismatch=(item:EditEffect)=>templateMismatch(item, hasSource ? mode : undefined, hasSource ? duration : undefined, props.requiredAspect);
  const compatibleOnly=browse.compatibleOnly !== false;
  const contextKey=`${mode || ''}:${props.requiredAspect || ''}:${duration ?? ''}`;
  const previousContext=useRef(contextKey);
  useEffect(()=>{if(previousContext.current!==contextKey){previousContext.current=contextKey;updateBrowse({compatibleOnly:true,aspect:'all',kind:'all',limit:12,scroll:0});}},[contextKey]);
  const notReady=(item:EditEffect)=>!item.available && !templateNeedsPreparation(item);
  const unknownAspect=(item:EditEffect)=>props.requiredAspect && !templateAspects(item).length ? '模板未标注画幅，请核对样片后再选用。' : '';
  const filterMismatch=(item:EditEffect)=>mismatch(item) || unknownAspect(item) || (props.hideUnavailablePersonal && item.personal_package && notReady(item) ? '请先导入个人模板。' : '');
  const condition=(item:EditEffect)=>mismatch(item) || unknownAspect(item) || (!item.available ? templateNeedsPreparation(item) ? '首次使用需准备，选用后自动下载。' : item.reason || '此模板暂不可用，请先完成准备。' : '');
  const contextLabel=[props.requiredAspect ? props.requiredAspect==='landscape' ? '16:9 横屏' : '9:16 竖屏' : props.aspectLabel ? '比例待确认' : '', hasSource && mode ? mode==='presenter' ? '人物视频' : '无数字人（纯配音）' : '', hasSource && duration ? templateTimeLabel(duration) : ''].filter(Boolean).join(' · ');
  const categories=['全部',...new Set(items.map(templateCategory))];
  const fixedAspect = Boolean(props.aspectLabel);
  const filtered=filterTemplates(items,fixedAspect ? {...browse,aspect:'all'} : browse,prefs,filterMismatch);
  const matching=items.filter(item=>!filterMismatch(item));
  const compactItems=recommendTemplates(matching,3);
  if (!compatibleOnly && compactItems.length<3) compactItems.push(...recommendTemplates(items.filter(item=>filterMismatch(item)),3-compactItems.length));
  const selectedItem=props.selectionMode==='single'?items.find(item=>selected.includes(item.id)):undefined;
  if(selectedItem && (!compatibleOnly || !filterMismatch(selectedItem)) && !compactItems.some(item=>item.id===selectedItem.id))compactItems.splice(0,1,selectedItem);
  const visible=props.compact?compactItems:filtered.slice(0,browse.limit);
  const item=items.find(i=>i.id===detail);
  const open=(id:string)=>{setDetail(id);setPlaying(false);setLoading(false);setFailed(false);persist({...prefs,recent:[identity(id),...prefs.recent.filter(x=>x!==identity(id))].slice(0,20)});};
  const close=()=>{setDetail(null);setPlaying(false);};
  const choose=(id:string)=>{if(items.find(effect=>effect.id===id)?.verification_pending)return;return props.onChoose(id);};
  const favorite=(id:string)=>{const name=identity(id);persist({...prefs,favorites:prefs.favorites.includes(name)?prefs.favorites.filter(x=>x!==name):[...prefs.favorites,name]});};
  return <div className={`tb-library${props.compact?" tb-compact":""}`} data-selection-mode={props.selectionMode || "multiple"}>
    <div className="mg-entry-row">
    <label className="tb-compatible-filter"><input type="checkbox" checked={compatibleOnly} onChange={event=>setFilter({compatibleOnly:event.target.checked,section:'all'})}/>仅显示符合当前条件的模板</label>
    <div className="mg-top-actions"><MotionGitGuide active={active} aspect={props.requiredAspect || aspect} mode={mode} /></div>
    </div>
    {(contextLabel || fixedAspect)&&<p className="tb-context">{props.aspectLabel || '当前条件'}：{contextLabel || '比例待确认'}{(!fixedAspect || props.requiredAspect) && <> · 符合本次条件 {matching.length} 套</>}{props.onEditAspect && <button type="button" className="pd-text-button" disabled={disabled || busy} onClick={props.onEditAspect}>修改成片比例</button>}</p>}
    {!props.compact&&<><header className="tb-header"><div><span className="ee-eyebrow">模板库</span><h3>选一个风格，讲好你的内容</h3><p>{hasSource?`${props.sourceLabel||'已选剪辑来源'}${duration?` · ${timeLabel(duration)}`:''}。默认只显示符合当前条件的模板。`:'先浏览效果、收藏喜欢的风格。选定后再准备本次素材。'}</p></div><TemplateLibraryUpdate value={props.updateState || {checking:false,updateError:null,feedback:""}} disabled={disabled || busy} onCheck={props.onSync}/></header>
    <div className="tb-toolbar"><label className="tb-search"><span aria-hidden="true">⌕</span><input type="search" aria-label="搜索剪辑模板" placeholder="搜索风格、名称或用途" maxLength={120} value={query} onChange={e=>setQuery(e.target.value)}/></label>{!fixedAspect&&<label className="tb-ratio">画幅<select aria-label="筛选模板画幅" value={aspect} onChange={e=>setAspect(e.target.value)}><option value="all">全部画幅</option><option value="landscape">横屏</option><option value="portrait">竖屏</option></select></label>}<label className="tb-ratio">人物视频<select aria-label="筛选制作方式" value={kind} onChange={e=>setKind(e.target.value)}><option value="all">全部方式</option><option value="required">人物必需</option><option value="optional">人物可选</option><option value="unsupported">不支持人物</option><option value="presenter">支持人物视频</option><option value="narration">支持纯配音</option></select></label></div>
    <nav className="tb-categories" aria-label="模板用途">{categories.map(name=><button type="button" key={name} aria-pressed={category===name} onClick={()=>setCategory(name)}>{name}</button>)}</nav>
    <div className="tb-tabs" role="group" aria-label="浏览范围">{[['recommended','推荐'],['all',`全部 ${items.length}`],['favorites','收藏'],['recent','最近浏览']].map(([value,label])=><button key={value} type="button" aria-pressed={section===value} onClick={()=>setSection(value)}>{label}</button>)}<span className="tb-count">{props.selectionMode==='single'?'单选 · 一个版本':'多选 · 最多 8 个版本'} · 已展示 {visible.length} / {filtered.length} 个</span></div>
    </>}
    <div ref={scroller} className="tb-results-scroll" aria-label="模板列表" onScroll={event=>updateBrowse({scroll:event.currentTarget.scrollTop})}>
    <div className="tb-grid">{visible.map(effect=>{
      const chosen=selected.includes(effect.id),starred=prefs.favorites.includes(identity(effect.id)),reason=mismatch(effect),unavailable=notReady(effect),note=condition(effect);
      return <article className={'tb-card'+(chosen?' is-selected':'')+(reason || unavailable?' is-unavailable':'')} data-template-state={reason?'incompatible':unavailable?'unavailable':unknownAspect(effect)?'unverified':effect.available?'ready':'preparation'} key={effect.id} data-effect-id={effect.id}>
        <button type="button" className="tb-cover" aria-label={`预览 ${effect.name}`} onClick={()=>open(effect.id)}>
          {effect.poster_url?<img src={effect.poster_url} alt="" loading="lazy" decoding="async"/>:<span className="tb-placeholder">{templateCategory(effect)}</span>}
          {effect.preview_url && <span className="tb-play" aria-hidden="true">▷</span>}<span className="tb-cover-tag">{templateAspectLabel(effect)}</span><span className="tb-time">{effect.imported ? "本机模板" : "示例 "+timeLabel(effect.duration)}</span>{chosen&&<span className="tb-chosen">✓ 已选</span>}
        </button>
        <div className="tb-card-heading"><button type="button" className="tb-title" onClick={()=>open(effect.id)}>{effect.name}</button><button type="button" className="tb-star" aria-label={`${starred?'取消收藏':'收藏'} ${effect.name}`} aria-pressed={starred} onClick={()=>favorite(effect.id)}>{starred?'★':'☆'}</button></div>
        <div className="tb-card-footer"><span className="tb-purpose">{templateCategory(effect)}</span><span title={presenterDescription(effect)}>{presenterLabel(effect)}</span><button type="button" className="tb-use" disabled={disabled||busy} onClick={()=>(reason||unavailable)&&(props.selectionMode==='single'||!chosen)?open(effect.id):void choose(effect.id)}>{chosen?(props.selectionMode==='single'?'已选用':'取消选用'):(reason||unavailable)?'查看条件':'选用'}</button></div>
        {note&&<p className="tb-condition" role="note">{reason?'本次不适用：':unavailable?'暂不可用：':''}{note}</p>}
      </article>;
    })}</div>
    {!visible.length&&<div className="tb-empty">{section==='favorites'?'点卡片上的星标，将喜欢的模板收在这里。':section==='recent'?'打开模板预览后，会显示在这里。':compatibleOnly && !matching.length ? '当前成片比例、来源方式或时长没有匹配的模板。查看全部可核对每个模板的适用条件。' : '没有找到匹配模板，试试其他分类或关键词。'}<button type="button" className="pd-text-button" onClick={()=>{setFilter({query:'',category:'全部',aspect:'all',kind:'all',section:'all',compatibleOnly:false});}}>查看全部模板</button></div>}
    {!props.compact&&visible.length>0&&<div className="tb-more">{section==='recommended'?<button type="button" className="pd-secondary" onClick={()=>setSection('all')}>查看全部 {items.length} 个模板</button>:visible.length<filtered.length?<button type="button" className="pd-secondary" onClick={()=>updateBrowse({limit:browse.limit+12})}>加载更多 · 还有 {filtered.length-visible.length} 个</button>:<span>已展示全部匹配模板</span>}</div>}
    </div>
    {props.compact&&<button type="button" className="pd-text-button tb-browse-all" onClick={props.onBrowse}>查看全部 {items.length} 个模板</button>}
    {!props.compact&&selected.length>0&&<div className="tb-selection" aria-label="已选模板"><strong>已选 {selected.length} 套</strong><div>{selected.map(id=><button type="button" key={id} disabled={disabled||busy} onClick={()=>props.selectionMode==='single'&&items.some(i=>i.id===id)?open(id):void choose(id)}>{items.find(i=>i.id===id)?.name||id}{props.selectionMode!=='single'&&<span aria-hidden="true"> ×</span>}</button>)}</div><span>{props.selectionMode==='single'?(selected.length>1?`原提交保留 ${selected.length} 个版本`:'本次生成一个视频'):hasSource?'每套会生成一个独立版本':'添加剪辑来源后开始制作'}</span></div>}
    {busy&&<p className="tb-preparing" role="status">正在准备选中的模板，首次下载可能需要一些时间，已有任务会保留。</p>}
    {item&&<ProductionModal title={item.name} onClose={close} wide><div className="tb-detail">
      <div className="tb-player">{item.imported && !item.preview_url ? <div className="mg-preview-info"><strong>{item.name}</strong><p>本机版本 {item.package_version}</p><p>可在「导入与管理」设置 MP4 样片。没有样片也可直接选用。</p></div> : playing?<><MediaPreview key={`${item.id}:${attempt}`} controls autoPlay playsInline preload="metadata" src={item.preview_url} poster={item.poster_url} onLoadedData={()=>setLoading(false)} onPlaying={()=>setLoading(false)} onWaiting={()=>setLoading(true)} onError={()=>{setLoading(false);setFailed(true);}} aria-label={`${item.name} 效果预览`}/>{loading&&!failed&&<span className="tb-player-status" role="status">正在加载预览…</span>}{failed&&<div className="tb-player-status">预览暂时无法加载<button type="button" className="pd-secondary" onClick={()=>{setAttempt(n=>n+1);setFailed(false);setLoading(true);}}>重试</button></div>}</>:<button type="button" className="tb-start-preview" aria-label={`播放 ${item.name}`} onClick={()=>{setPlaying(true);setLoading(true);}}><img src={item.poster_url} alt=""/><span>▷ 播放完整示例</span></button>}</div>
      <aside><span className="tb-purpose">{templateCategory(item)}</span><h4>用这个模板制作</h4><dl><dt>剪辑来源</dt><dd>{presenterLabel(item)} · {presenterDescription(item)}</dd><dt>输出画幅</dt><dd>{templateAspectLabel(item)}</dd><dt>本次来源时长</dt><dd>{hasSource&&duration?templateTimeLabel(duration):'尚未选择'}</dd><dt>支持来源时长</dt><dd>{(templateDurationLabel(item)||'选用时核对').split('，').map((part,index,parts)=><span key={index} style={{display:'inline-block'}}>{part}{index<parts.length-1?'，':''}</span>)}</dd></dl>
      <p className="tb-detail-hint">{item.imported ? "使用本人授权的模板和本机素材。制作时核对原包并准备依赖。" : "预览展示模板样例。制作时使用你的内容和素材，首次选用会自动准备模板。"}</p>
      {condition(item)&&<p className="ee-notice">{condition(item)}</p>}
      <button type="button" className="pd-primary tb-detail-use" disabled={disabled||busy||(!!mismatch(item)||notReady(item))&&!(selected.includes(item.id)&&props.selectionMode!=='single')} onClick={()=>void choose(item.id)}>{selected.includes(item.id)?(props.selectionMode==='single'?'已选用':'取消选用'):'使用此模板'}</button>
      {item.sample_note&&<details className="tb-notes"><summary>样例说明</summary><p>{templateSampleNote(item.sample_note)}</p></details>}
      {props.details?.(item)}
      </aside></div></ProductionModal>}
  </div>;
}

