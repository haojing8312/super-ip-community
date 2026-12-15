import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { api } from "./api";
import BilibiliPublishSettings from "./BilibiliPublishSettings";
import { biliChoice, splitBiliTags, type BiliField, type BiliOptions, type BiliValue } from "./bilibili-publish-options";

export default function PlatformPublishSettings(props: {
  accountId: string; platform: string; userId: string; fields: BiliField[]; option: BiliOptions; bodies: string[];
  automaticOptions?: BiliOptions[];
  onChange: (value: BiliOptions) => void; onApplyTags: (tags: string[]) => void;
  renderOption: (id: string, field: BiliField, value: BiliValue | undefined, onChange: (value: BiliValue | undefined) => void) => ReactNode;
}) {
  return props.platform === "bilibili" ? <BilibiliPublishSettings {...props} /> : <SimpleSettings key={`${props.userId}:${props.accountId}`} {...props} />;
}

function SimpleSettings({ accountId, platform, userId, fields, option, bodies, automaticOptions, onChange, onApplyTags, renderOption }: Parameters<typeof PlatformPublishSettings>[0]) {
  const prefix=useId(), latest=useRef({option,onChange,fields}); latest.current={option,onChange,fields};
  const tagsEdited=useRef(false);
  const [tagsText,setTagsText]=useState(""), [saved,setSaved]=useState(false), [busy,setBusy]=useState(false), [message,setMessage]=useState("");
  const tags=splitBiliTags(tagsText);
  const [error,setError]=useState("");
  const endpoint=`/publishing/preferences/${encodeURIComponent(accountId)}`;
  useEffect(()=>{
    let active=true;
    void api<{option:BiliOptions;fixed_tags?:string[];saved:boolean;invalid_fields:string[]}>(endpoint).then(value=>{
      if(!active)return;if(!tagsEdited.current)setTagsText((value.fixed_tags||[]).map(tag=>"#"+tag).join(" "));setSaved(value.saved);
      const current=latest.current, next={...current.option};
      for(const [name,selected] of Object.entries(value.option)) if(!Object.hasOwn(next,name) && name==="visibility" && biliChoice(current.fields.find(field=>field.name===name)?.choices,selected)) next[name]=selected;
      if(JSON.stringify(next)!==JSON.stringify(current.option))current.onChange(next);
      if(value.invalid_fields.length)setMessage("部分常用设置已失效，请重新选择后保存。");
    }).catch(reason=>{if(active)setError(`常用设置暂未读取，当前输入保留：${reason instanceof Error?reason.message:"请稍后重试"}`);});
    return()=>{active=false;};
  },[endpoint,userId]);
  const update=(name:string,value:BiliValue|undefined)=>onChange({...latest.current.option,[name]:value??""});
  const persist=async(forget=false)=>{
    if(busy)return;setBusy(true);setError("");
    try {
      const common=platform==="kuaishou"&&option.visibility?{visibility:option.visibility}:{};
      await api(endpoint,{method:forget?"DELETE":"PUT",...(!forget&&{body:JSON.stringify({option:common,fixed_tags:tags})})});
      setSaved(!forget);if(forget)setTagsText("");setMessage(forget?"已忘记常用设置，当前视频填写保留。":"已记住此账号常用设置和固定话题。创作声明仍需逐次核对。");
    } catch(reason){setError(reason instanceof Error?reason.message:"保存未完成，请重试");}
    finally{setBusy(false);}
  };
  const primary=fields.filter(field=>field.name!=="publish_method");
  const shown={...automaticOptions?.[0],...option};
  const separateShorts=platform==="wxSph"&&bodies.length>1&&!Object.hasOwn(option,"short_title")&&automaticOptions?.some(value=>value.short_title);
  return <section className="bili-publish-settings" aria-label="平台发布设置">
    <div className="publish-option-fields">{primary.map(field=><label key={field.name}>{field.name==="short_title"&&bodies.length>1?"统一短标题（选填，填写后覆盖本批视频）":field.label}{field.required&&<em>必填</em>}{renderOption(`${prefix}-${field.name}`,field,field.name==="short_title"&&separateShorts?"":shown[field.name],value=>update(field.name,value))}</label>)}</div>
    {separateShorts&&<details className="publish-more"><summary>各视频已有独立短标题</summary>{automaticOptions?.map((value,index)=><p key={index} className="publish-muted">视频{index+1}：{String(value.short_title||"未填写，可选")}</p>)}</details>}
    <p className="publish-muted">请核对{bodies.length>1?"本批各视频":"本次视频"}的素材授权、原创归属和 AI 声明。创作声明按作品确认，不作为常用设置保存。</p>
    {["douyin","wxSph"].includes(platform)&&option.creation_statement!=="none"&&<p className="publish-muted">含 AI 或需核对声明时，将准备官方页面，由你核对声明后点击发表。</p>}
    {platform==="douyin"&&option.creation_statement==="none"&&bodies.some(body=>/(?:^|\s)[#＃]/u.test(body))&&<p className="publish-muted">带话题的抖音投稿将在官方页面核对话题后发表。</p>}
    <details className="publish-more"><summary>常用设置与固定话题{saved?" · 已记忆":""}</summary>
      <label>固定品牌话题（选填）<input aria-label="固定品牌话题" value={tagsText} onChange={event=>{tagsEdited.current=true;setTagsText(event.target.value);}} /></label>
      <small>只记忆长期使用的品牌词；本视频的主题话题由稿件生成。每个话题内不要留空格。</small>
      <div className="bili-preference-actions"><button type="button" className="text-button" disabled={busy} onClick={()=>void persist()}>记住为此账号常用设置</button>{saved&&<button type="button" className="text-button" disabled={busy} onClick={()=>void persist(true)}>忘记常用设置</button>}{!!tags.length&&<button type="button" className="text-button" disabled={busy} onClick={()=>onApplyTags(tags)}>带入本次正文</button>}</div>
    </details>
    {message&&<p className="publish-muted" role="status">{message}</p>}{error&&<p className="publish-field-error" role="alert">{error}</p>}
  </section>;
}
